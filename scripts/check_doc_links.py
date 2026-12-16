"""Validate Markdown links, aliases, budgets, and local-path hygiene across docs and rules."""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final, cast

_MAX_FILE_BYTES: Final[int] = 100_000
_AGENTS_MAX_BYTES: Final[int] = 16_384
_AGENTS_MAX_LINES: Final[int] = 120
_CODEX_CHAIN_MAX_BYTES: Final[int] = 32_768
_NOFOLLOW: Final[int] = getattr(os, "O_NOFOLLOW", 0)
_NONBLOCK: Final[int] = getattr(os, "O_NONBLOCK", 0)
_DOC_RELS: Final[tuple[str, ...]] = (
    "AGENTS.md",
    "packages/AGENTS.md",
    "rules/AGENTS.md",
    "docs/python-architecture-rules.md",
)
_RULE_DIRS: Final[tuple[Path, ...]] = (Path(".agents/rules"), Path(".claude/rules"))
_HOME_PATH_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<![A-Za-z0-9:/])(?:/Users/|/home/)[A-Za-z0-9._@-]+(?:/|\b)"
)
_FENCE_OPEN_RE: Final[re.Pattern[str]] = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_REF_DEF_RE: Final[re.Pattern[str]] = re.compile(r"^ {0,3}\[([^\]]+)\]:\s*<?([^\s>]+)>?")
_REF_USE_RE: Final[re.Pattern[str]] = re.compile(
    r"(`[^`\n]+`)|(?<![A-Za-z0-9_])\[(?:`[^`\n]+`|[^\]\n]+)\]\[([^\]]+)\]"
)


def _open_dir_chain(root: Path, parts: Sequence[str]) -> int | None:
    try:
        dfd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return None
    try:
        for part in parts:
            nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | _NOFOLLOW, dir_fd=dfd)
            os.close(dfd)
            dfd = nxt
    except OSError:
        os.close(dfd)
        return None
    return dfd


def _read_confined_text(root: Path, rel: Path) -> tuple[str | None, str | None]:
    if rel.is_absolute() or not rel.parts or ".." in rel.parts:
        return None, f"{rel}: unreadable or symlink rejected"
    dfd = _open_dir_chain(root, rel.parts[:-1])
    if dfd is None:
        return None, f"{rel}: unreadable or symlink rejected"
    try:
        fd = os.open(rel.parts[-1], os.O_RDONLY | _NOFOLLOW | _NONBLOCK, dir_fd=dfd)
    except OSError:
        return None, f"{rel}: unreadable or symlink rejected"
    finally:
        os.close(dfd)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None, f"{rel}: not a regular file"
        data = os.read(fd, _MAX_FILE_BYTES + 1)
    except OSError:
        return None, f"{rel}: read failed"
    finally:
        os.close(fd)
    if len(data) > _MAX_FILE_BYTES:
        return None, f"{rel}: exceeds {_MAX_FILE_BYTES} byte limit"
    try:
        return data.decode("utf-8"), None
    except UnicodeDecodeError:
        return None, f"{rel}: invalid UTF-8"


def _is_closing_fence(line: str, char: str, min_len: int) -> bool:
    stripped = line.rstrip(" \t")
    leading = len(stripped) - len(stripped.lstrip(" "))
    if leading > 3:
        return False
    run = stripped[leading:]
    return len(run) >= min_len and set(run) == {char}


def _iter_non_fenced_lines(text: str) -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    fence_char: str | None = None
    fence_len = 0
    for idx, line in enumerate(text.splitlines(), start=1):
        if fence_char is None:
            m = _FENCE_OPEN_RE.match(line)
            if m is not None and not (m.group(1)[0] == "`" and "`" in line[m.end() :]):
                fence_char, fence_len = m.group(1)[0], len(m.group(1))
            else:
                out.append((idx, line))
        elif _is_closing_fence(line, fence_char, fence_len):
            fence_char, fence_len = None, 0
    return out


def _check_link_target(root: Path, rel: Path, line_no: int, target: str, issues: list[str]) -> None:
    clean = target.strip().split()[0].strip("<>") if target.strip() else ""
    if not clean or clean.startswith(("http://", "https://", "mailto:", "#")):
        return
    if clean.startswith(("file://", "/Users/", "/home/", "~/")):
        issues.append(f"{rel}:{line_no}: forbidden_local_link")
        return
    dest = ((root / rel).parent / clean.split("#", 1)[0]).resolve()
    if not dest.is_relative_to(root.resolve()) or not dest.exists():
        issues.append(f"{rel}:{line_no}: broken_relative_link")


def _collect_ref_defs(lines: Sequence[tuple[int, str]]) -> dict[str, tuple[int, str]]:
    refs: dict[str, tuple[int, str]] = {}
    for ln, line in lines:
        if (m := _REF_DEF_RE.match(line)) is not None:
            _ = refs.setdefault(m.group(1).lower(), (ln, m.group(2)))
    return refs


def _read_balanced_paren(line: str, start: int) -> tuple[str | None, int]:
    j, n, depth = start, len(line), 1
    while j < n and depth > 0:
        depth += 1 if line[j] == "(" else (-1 if line[j] == ")" else 0)
        j += 1
    return (line[start : j - 1], j) if depth == 0 else (None, start)


def _scan_inline_targets(line: str) -> list[str]:
    targets: list[str] = []
    i, n = 0, len(line)
    while i < n:
        if line[i] == "`":
            end = line.find("`", i + 1)
            i = n if end == -1 else end + 1
        elif line[i : i + 2] == "](":
            dest, nxt = _read_balanced_paren(line, i + 2)
            if dest is not None:
                targets.append(dest)
                i = nxt
            else:
                i += 2
        else:
            i += 1
    return targets


def check_markdown_text(root: Path, rel: Path, text: str, issues: list[str]) -> None:
    """Validate inline links, CommonMark reference links, and local paths in one Markdown file."""
    if _HOME_PATH_RE.search(text):
        issues.append(f"{rel}: machine_local_home_path")
    lines = _iter_non_fenced_lines(text)
    refs = _collect_ref_defs(lines)
    for ln, target in refs.values():
        _check_link_target(root, rel, ln, target, issues)
    for ln, line in lines:
        for target in _scan_inline_targets(line):
            _check_link_target(root, rel, ln, target, issues)
        for tok in _REF_USE_RE.finditer(line):
            if tok.group(2) is not None and tok.group(2).lower() not in refs:
                issues.append(f"{rel}:{ln}: broken_reference_link")


def _collect_targets(root: Path, issues: list[str]) -> list[Path]:
    targets = [Path(rel) for rel in _DOC_RELS]
    for r_dir in _RULE_DIRS:
        dfd = _open_dir_chain(root, r_dir.parts)
        if dfd is None:
            issues.append(f"{r_dir}: required non-symlink directory missing")
            continue
        os.close(dfd)
        names = sorted(p.name for p in (root / r_dir).iterdir() if p.suffix == ".md")
        targets.extend(r_dir / name for name in names)
    return targets


def _check_aliases(root: Path, issues: list[str]) -> None:
    for alias in ("CLAUDE.md", "AGENT.md"):
        p = root / alias
        if not p.is_symlink() or os.readlink(p) != "AGENTS.md":
            issues.append(f"{alias}: must be a direct relative symlink to AGENTS.md")


def _check_doc_budgets(sizes: dict[str, int], agents_lines: int, issues: list[str]) -> None:
    if sizes.get("AGENTS.md", 0) > _AGENTS_MAX_BYTES or agents_lines > _AGENTS_MAX_LINES:
        issues.append(f"AGENTS.md exceeds {_AGENTS_MAX_BYTES}B / {_AGENTS_MAX_LINES} lines")
    for child in ("packages/AGENTS.md", "rules/AGENTS.md"):
        if sizes.get("AGENTS.md", 0) + sizes.get(child, 0) >= _CODEX_CHAIN_MAX_BYTES:
            issues.append(f"Codex chain AGENTS.md + {child} exceeds {_CODEX_CHAIN_MAX_BYTES}B")


def run_link_checks(root: Path) -> tuple[str, ...]:
    """Validate aliases, AGENTS.md budgets, links, and local-path hygiene across docs and rules."""
    issues: list[str] = []
    _check_aliases(root, issues)
    sizes: dict[str, int] = {}
    agents_lines = 0
    for rel in _collect_targets(root, issues):
        text, err = _read_confined_text(root, rel)
        if err or text is None:
            issues.append(err or f"{rel}: unreadable")
            continue
        rel_str = rel.as_posix()
        if rel_str in _DOC_RELS:
            sizes[rel_str] = len(text.encode("utf-8"))
        if rel_str == "AGENTS.md":
            agents_lines = len(text.splitlines())
        check_markdown_text(root, rel, text, issues)
    _check_doc_budgets(sizes, agents_lines, issues)
    return tuple(issues)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate Markdown links and local-path hygiene.")
    _ = parser.add_argument("--root", type=Path, default=Path("."))
    _ = parser.add_argument("--format", choices=("text", "json"), default="text")
    ns = parser.parse_args(argv)
    issues = run_link_checks(cast(Path, ns.root))
    if cast(str, ns.format) == "json":
        payload = {"ok": not issues, "issues": list(issues)}
        _ = sys.stdout.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    elif issues:
        _ = sys.stderr.write("\n".join(f"FAIL {item}" for item in issues) + "\n")
    else:
        _ = sys.stdout.write("OK check_doc_links: 0 issues\n")
    return 1 if issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
