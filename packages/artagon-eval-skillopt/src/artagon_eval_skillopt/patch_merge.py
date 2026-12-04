"""Validate a full Markdown candidate and render an unapplied promotion patch."""

from __future__ import annotations

import re
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import Final, Protocol

from expression import NOTHING, Error, Ok, Option, Some
from pydantic import Field

from artagon_eval_core.domain.errors import EvalResult, SchemaUsageError
from artagon_eval_core.domain.primitives import static_redacted_literal
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_core.ports.filesystem import FilesystemPort
from artagon_eval_core.runtime.patch import PromotionPatch, render_unified_skill_patch

MAX_SKILL_BYTES: Final = 1_048_576
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_ATX = re.compile(r"^ {0,3}#{1,6}(?:[ \t]|$)")
_SETEXT = re.compile(r"^ {0,3}(?:=+|-+)[ \t]*$")


@dataclass(frozen=True, slots=True)
class MarkdownSection:
    heading: str
    body: str


class SectionParser(Protocol):
    def __call__(self, body: str) -> tuple[MarkdownSection, ...] | None: ...


class SectionEdit(FrozenModel):
    section: int = Field(ge=0)
    body: str


class CandidateEdits(FrozenModel):
    edits: tuple[SectionEdit, ...]


def _invalid() -> SchemaUsageError:
    return SchemaUsageError(
        reason_code="skill_patch_invalid",
        message=static_redacted_literal("Invalid skill patch candidate"),
    )


def _frontmatter(text: str) -> tuple[str, str] | None:
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].removeprefix("\ufeff").rstrip("\r\n") != "---":
        return ("", text)
    for index, line in enumerate(lines[1:], 1):
        if line.rstrip("\r\n") in ("---", "..."):
            return ("".join(lines[: index + 1]), "".join(lines[index + 1 :]))
    return None


def _fence_after(line: str, active: str) -> str:
    match = _FENCE.match(line)
    if match is None:
        return active
    fence, trailing = match.groups()
    if not active:
        return "" if fence[0] == "`" and "`" in trailing else fence
    if fence[0] == active[0] and len(fence) >= len(active) and not trailing.strip():
        return ""
    return active


def _heading_spans(lines: list[str]) -> tuple[tuple[int, int], ...] | None:
    spans: list[tuple[int, int]] = []
    active = ""
    previous_text = False
    for index, raw in enumerate(lines):
        line = raw.rstrip("\r\n")
        was_fenced = bool(active)
        active = _fence_after(line, active)
        if was_fenced or active:
            previous_text = False
            continue
        if _ATX.match(line):
            spans.append((index, index + 1))
            previous_text = False
        elif previous_text and _SETEXT.fullmatch(line):
            spans.append((index - 1, index + 1))
            previous_text = False
        else:
            previous_text = _setext_text(line)
    return None if active else tuple(spans)


def _setext_text(line: str) -> bool:
    return bool(line.strip()) and not line.startswith(("    ", "\t"))


def parse_markdown_sections(body: str) -> tuple[MarkdownSection, ...] | None:
    """Split top-level headings and fenced code without rewriting any bytes."""
    lines = body.splitlines(keepends=True)
    spans = _heading_spans(lines)
    if spans is None:
        return None
    boundaries = ((0, 0), *spans, (len(lines), len(lines)))
    return tuple(
        MarkdownSection("".join(lines[start:end]), "".join(lines[end:next_start]))
        for (start, end), (next_start, _) in pairwise(boundaries)
    )


def _decode(data: bytes) -> str | None:
    if len(data) > MAX_SKILL_BYTES or b"\0" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _no_patch(_: Path) -> Option[PromotionPatch]:
    return NOTHING


def read_skill_sections(
    seed: bytes, parser: SectionParser = parse_markdown_sections
) -> EvalResult[tuple[str, tuple[MarkdownSection, ...]]]:
    text = _decode(seed)
    parts = None if text is None else _frontmatter(text)
    if parts is None:
        return Error(_invalid())
    frontmatter, body = parts
    sections = parser(body)
    return Error(_invalid()) if sections is None else Ok((frontmatter, sections))


def apply_section_edits(
    frontmatter: str, sections: tuple[MarkdownSection, ...], candidate: CandidateEdits
) -> EvalResult[bytes]:
    """Replace only identified section bodies while preserving the seed's headings."""
    updates = {edit.section: edit.body for edit in candidate.edits}
    if len(updates) != len(candidate.edits) or any(key >= len(sections) for key in updates):
        return Error(_invalid())
    return _join_sections(frontmatter, sections, updates)


def _join_sections(
    frontmatter: str, sections: tuple[MarkdownSection, ...], updates: dict[int, str]
) -> EvalResult[bytes]:
    blocks = tuple(
        section.heading + updates.get(index, section.body) for index, section in enumerate(sections)
    )
    body = "".join(blocks)
    parsed = parse_markdown_sections(body)
    if parsed is None or _headings(parsed) != _headings(sections):
        return Error(_invalid())
    try:
        encoded = (frontmatter + body).encode("utf-8")
    except UnicodeEncodeError:
        return Error(_invalid())
    return Error(_invalid()) if _decode(encoded) is None else Ok(encoded)


def _headings(sections: tuple[MarkdownSection, ...]) -> tuple[str, ...]:
    return tuple(section.heading for section in sections)


def merge_skill_patch(
    fs: FilesystemPort, repo_root: Path, target: str, before: bytes, after: bytes
) -> EvalResult[Option[PromotionPatch]]:
    """Validate a complete candidate; never write the target or the resulting patch."""
    old, new = _decode(before), _decode(after)
    if old is None or new is None:
        return Error(_invalid())
    old_parts, new_parts = _frontmatter(old), _frontmatter(new)
    if old_parts is None or new_parts is None:
        return Error(_invalid())
    if old_parts[0] != new_parts[0] or parse_markdown_sections(new_parts[1]) is None:
        return Error(_invalid())
    if old == new:
        return fs.resolve_contained(repo_root, target).map(_no_patch)
    return render_unified_skill_patch(fs, repo_root, target, old, new).map(Some)
