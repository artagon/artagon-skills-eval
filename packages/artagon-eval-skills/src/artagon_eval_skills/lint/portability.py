"""Tier-1 portability and hygiene: budgets, link targets, machine-local paths, symlinks."""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Final, Literal
from urllib.parse import unquote

from artagon_eval_core.domain.primitives import RedactedStr, static_redacted_literal
from artagon_eval_skills.lint.models import LintFinding, LintSeverity, PortabilityBudget
from artagon_eval_skills.lint.scan import ScannedFile, SkillContext

LinkKind = Literal["skip", "absolute", "relative"]
type _Verdict = tuple[LintSeverity, str, RedactedStr]
type LocalPathHit = tuple[int, str, RedactedStr]

EVALS_PREFIX: Final[str] = "evals/"
_TEXT_SUFFIXES: Final[frozenset[str]] = frozenset(
    {".md", ".markdown", ".txt", ".json", ".yaml", ".yml", ".toml", ".sh", ".bash", ".zsh"}
    | {".py", ".js", ".ts", ".ini", ".cfg", ".csv", ".xml", ".html"}
)
_LOCAL_PATH_RULES: Final[tuple[tuple[str, re.Pattern[str], RedactedStr], ...]] = (
    (
        "machine-local-home-path",
        re.compile(r"(?<![A-Za-z0-9_.~-])/(?:Users|home)/[A-Za-z0-9._-]+"),
        static_redacted_literal("Machine-local home directory path is not portable"),
    ),
    (
        "machine-local-windows-path",
        re.compile(
            r"(?<![A-Za-z0-9])(?:[A-Za-z]:\\{1,2}(?:Users|Documents and Settings)\b"
            r"|[A-Z]:\\{1,2}[A-Za-z0-9_.$%-]{2,}\\)"
        ),
        static_redacted_literal("Machine-local Windows drive path is not portable"),
    ),
    (
        "file-uri",
        re.compile(r"(?i)\bfile://"),
        static_redacted_literal("Local file-scheme URI is not portable"),
    ),
    (
        "hardcoded-source-repo-path",
        re.compile(r"artagon[-_]scripts/"),
        static_redacted_literal("Hardcoded path into the origin scripts repository"),
    ),
)
_FENCE_RE: Final[re.Pattern[str]] = re.compile(r"^\s{0,3}(?:```|~~~)")
_INLINE_CODE_RE: Final[re.Pattern[str]] = re.compile(r"`[^`\n]*`")
_INLINE_LINK_RE: Final[re.Pattern[str]] = re.compile(
    r"!?\[[^\]\n]*\]\(\s*(<[^>\n]*>|[^)\s]+)[^)\n]*\)"
)
_REF_DEF_RE: Final[re.Pattern[str]] = re.compile(
    r"""^\s{0,3}\[(?!\^)[^\]\n]+\]:\s*(<[^>\n]*>|\S+)\s*(?:"[^"]*"|'[^']*'|\([^)]*\))?\s*$"""
)
_SCHEME_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]+:")
_DRIVE_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z]:[\\/]")
_TEMPLATE_CHARS: Final[frozenset[str]] = frozenset("<>{}$*|")

_M_SYMLINK: Final = static_redacted_literal("Symlinked path inside a skill is not portable")
_M_UNREADABLE: Final = static_redacted_literal("Path is not a readable regular file or directory")
_M_NON_UTF8: Final = static_redacted_literal("Text file is not valid UTF-8")
_M_OVERSIZE: Final = static_redacted_literal("File exceeds the scan size cap and was not scanned")
_M_SKILL_OVERSIZE: Final = static_redacted_literal("SKILL.md exceeds the scan size cap")
_M_TRUNCATED: Final = static_redacted_literal("Skill tree exceeds the file cap; scan is partial")
_M_ABSOLUTE: Final = static_redacted_literal("Markdown link target must be a relative path")


def local_path_hits(text: str) -> Iterator[LocalPathHit]:
    """Yield `(line, rule_id, message)` for each machine-local path pattern in `text`."""
    for line_no, line in enumerate(text.split("\n"), start=1):
        for rule_id, pattern, message in _LOCAL_PATH_RULES:
            if pattern.search(line) is not None:
                yield (line_no, rule_id, message)


def extract_link_targets(markdown: str) -> tuple[tuple[int, str], ...]:
    """Return `(line, raw_target)` for inline links and reference definitions outside code."""
    out: list[tuple[int, str]] = []
    fenced = False
    for line_no, line in enumerate(markdown.split("\n"), start=1):
        if _FENCE_RE.match(line) is not None:
            fenced = not fenced
            continue
        if fenced:
            continue
        prose = _INLINE_CODE_RE.sub("", line)
        out.extend((line_no, found.group(1)) for found in _INLINE_LINK_RE.finditer(prose))
        ref = _REF_DEF_RE.match(prose)
        if ref is not None:
            out.append((line_no, ref.group(1)))
    return tuple(out)


def classify_link_target(raw: str) -> tuple[LinkKind, str]:
    """Classify a markdown link target; only `relative` targets are resolved on disk."""
    target = raw.strip().removeprefix("<").removesuffix(">").strip()
    if not target or target.startswith(("#", "//")) or _TEMPLATE_CHARS & set(target):
        return ("skip", target)
    if _DRIVE_RE.match(target) is not None or target.startswith(("/", "~")) or "\\" in target:
        return ("absolute", target)
    if _SCHEME_RE.match(target) is not None:
        return ("skip", target)
    path = unquote(target.split("#", 1)[0].split("?", 1)[0])
    if _is_absolute_path(path):
        return ("absolute", path)
    return ("relative", path) if path else ("skip", target)


def _is_absolute_path(path: str) -> bool:
    return _DRIVE_RE.match(path) is not None or path.startswith(("/", "~")) or "\\" in path


def is_relative_only(raw: str) -> bool:
    """True when `raw` is a relative path that never climbs out with a `..` segment."""
    kind, path = classify_link_target(raw)
    return kind == "relative" and ".." not in path.split("/")


def body_line_count(text: str) -> int:
    """Count SKILL.md body lines after the closing frontmatter delimiter."""
    lines = text.removeprefix("﻿").split("\n")
    if lines[0].strip() == "---":
        for idx in range(1, len(lines)):
            if lines[idx].strip() == "---":
                return len("\n".join(lines[idx + 1 :]).strip().splitlines())
    return len(text.strip().splitlines())


def _state_verdict(item: ScannedFile) -> _Verdict | None:
    is_skill_md = item.rel == "SKILL.md"
    match item.state:
        case "symlink":
            return ("error", "symlinked-path", _M_SYMLINK)
        case "unreadable":
            return ("error", "unreadable-path", _M_UNREADABLE)
        case "oversize" if is_skill_md:
            return ("error", "skill-md-bytes-over-budget", _M_SKILL_OVERSIZE)
        case "oversize":
            return ("warning", "file-oversize-unscanned", _M_OVERSIZE)
        case "binary" if Path(item.rel).suffix.lower() in _TEXT_SUFFIXES:
            return ("error", "non-utf8-text-file", _M_NON_UTF8)
        case _:
            return None


def _state_findings(ctx: SkillContext) -> Iterator[LintFinding]:
    for item in ctx.files:
        verdict = _state_verdict(item)
        if verdict is not None:
            yield ctx.finding("tier1", verdict[0], verdict[1], verdict[2], item.rel)
    if ctx.truncated:
        yield ctx.finding("tier1", "error", "skill-tree-truncated", _M_TRUNCATED)


def _budget_findings(ctx: SkillContext, budget: PortabilityBudget) -> Iterator[LintFinding]:
    text = ctx.text_of("SKILL.md")
    if text is None:
        return
    measures: tuple[tuple[str, LintSeverity, str, int, int], ...] = (
        ("bytes", "error", "bytes", len(text.encode("utf-8")), budget.max_skill_md_bytes),
        ("lines", "warning", "lines", len(text.splitlines()), budget.max_skill_md_lines),
        ("body-lines", "warning", "body lines", body_line_count(text), budget.max_body_lines),
        ("words", "warning", "words", len(text.split()), budget.max_words),
    )
    for slug, severity, unit, actual, limit in measures:
        if actual > limit:
            message = ctx.scrubber.scrub(f"SKILL.md has {actual} {unit}; budget is {limit}")
            yield ctx.finding(
                "tier1", severity, f"skill-md-{slug}-over-budget", message, "SKILL.md"
            )


def _outside_root(ctx: SkillContext, resolved: Path, target: str) -> _Verdict | None:
    root_real = Path(os.path.realpath(ctx.root))
    resolved_real = Path(os.path.realpath(resolved))
    if not resolved_real.is_relative_to(root_real):
        text = ctx.scrubber.scrub(f"Relative link leaves the lint root: {target}")
        return ("error", "link-escapes-root", text)
    try:
        _ = resolved.relative_to(ctx.root)
    except ValueError:
        text = ctx.scrubber.scrub(f"Relative link leaves the lint root: {target}")
        return ("error", "link-escapes-root", text)
    return None


def _has_symlink_component(root: Path, resolved: Path) -> bool:
    current = root
    for part in resolved.relative_to(root).parts:
        current = current / part
        if os.path.islink(current):
            return True
    return False


def _judge_link(ctx: SkillContext, base: Path, kind: LinkKind, target: str) -> _Verdict | None:
    if kind == "skip":
        return None
    if kind == "absolute":
        return ("error", "link-not-relative", _M_ABSOLUTE)
    resolved = Path(os.path.normpath(base / target))
    if (verdict := _outside_root(ctx, resolved, target)) is not None:
        return verdict
    if _has_symlink_component(ctx.root, resolved):
        return ("error", "symlinked-path", _M_SYMLINK)
    if not resolved.exists():
        text = ctx.scrubber.scrub(f"Relative link target does not exist: {target}")
        return ("error", "link-target-missing", text)
    if not resolved.is_relative_to(ctx.skill_dir):
        text = ctx.scrubber.scrub(f"Relative link points outside the skill directory: {target}")
        return ("warning", "link-outside-skill", text)
    return None


def _link_findings(ctx: SkillContext, item: ScannedFile) -> Iterator[LintFinding]:
    base = (ctx.skill_dir / item.rel).parent
    for line_no, raw in extract_link_targets(item.text):
        kind, target = classify_link_target(raw)
        verdict = _judge_link(ctx, base, kind, target)
        if verdict is not None:
            yield ctx.finding("tier1", verdict[0], verdict[1], verdict[2], item.rel, line_no)


def _content_findings(ctx: SkillContext) -> Iterator[LintFinding]:
    for item in ctx.files:
        if item.state != "text" or item.rel.startswith(EVALS_PREFIX):
            continue
        for line_no, rule_id, message in local_path_hits(item.text):
            yield ctx.finding("tier1", "error", rule_id, message, item.rel, line_no)
        if item.rel.lower().endswith((".md", ".markdown")):
            yield from _link_findings(ctx, item)


def check_portability(ctx: SkillContext, budget: PortabilityBudget) -> tuple[LintFinding, ...]:
    """Run every Tier-1 portability and hygiene check for one scanned skill."""
    return (*_state_findings(ctx), *_budget_findings(ctx, budget), *_content_findings(ctx))
