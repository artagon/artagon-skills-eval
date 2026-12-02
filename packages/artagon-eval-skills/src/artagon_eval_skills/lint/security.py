"""Tier-1 security: hidden/bidi Unicode detection and scrubber-backed secret/PII scanning."""

from __future__ import annotations

import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Final, Literal

from artagon_eval_core.domain.primitives import static_redacted_literal
from artagon_eval_core.ports.effects import SecretScrubberPort
from artagon_eval_skills.lint.models import LintFinding
from artagon_eval_skills.lint.portability import EVALS_PREFIX
from artagon_eval_skills.lint.scan import ScannedFile, SkillContext

HiddenKind = Literal["bidi", "zero-width", "tag", "format"]

BIDI_CODE_POINTS: Final[frozenset[int]] = frozenset(
    (0x061C, 0x200E, 0x200F, *range(0x202A, 0x202F), *range(0x2066, 0x206A))
)
ZERO_WIDTH_CODE_POINTS: Final[frozenset[int]] = frozenset((0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF))
TAG_BLOCK: Final[range] = range(0xE0000, 0xE0080)
_BOM: Final[str] = "﻿"

_M_HIT: Final = static_redacted_literal("Secret or PII detected by the scrubber; value withheld")


@dataclass(frozen=True, slots=True)
class HiddenCodePoint:
    """Location of one hidden code point; `line` and `column` are 1-based."""

    line: int
    column: int
    code_point: int
    kind: HiddenKind


def classify_code_point(code_point: int) -> HiddenKind | None:
    """Classify a code point as hidden (bidi, zero-width, tag, other `Cf`) or visible (None)."""
    if code_point in BIDI_CODE_POINTS:
        return "bidi"
    if code_point in ZERO_WIDTH_CODE_POINTS:
        return "zero-width"
    if code_point in TAG_BLOCK:
        return "tag"
    return "format" if unicodedata.category(chr(code_point)) == "Cf" else None


def _line_hits(line_no: int, line: str) -> Iterator[HiddenCodePoint]:
    for column, char in enumerate(line, start=1):
        if char.isascii() or (line_no == 1 and column == 1 and char == _BOM):
            continue
        kind = classify_code_point(ord(char))
        if kind is not None:
            yield HiddenCodePoint(line=line_no, column=column, code_point=ord(char), kind=kind)


def find_hidden_code_points(text: str) -> tuple[HiddenCodePoint, ...]:
    """Find every hidden code point; one leading U+FEFF byte-order mark is allowed."""
    if text.isascii():
        return ()
    return tuple(
        hit
        for line_no, line in enumerate(text.split("\n"), start=1)
        if not line.isascii()
        for hit in _line_hits(line_no, line)
    )


def secret_hit_lines(text: str, scrubber: SecretScrubberPort) -> tuple[int | None, ...]:
    """Return 1-based lines the scrubber changed; `(None,)` when a hit cannot be located."""
    if not text.strip():
        return ()
    scrubbed = scrubber.scrub(text)
    if scrubbed == text:
        return ()
    raw_lines, clean_lines = text.split("\n"), scrubbed.split("\n")
    if len(raw_lines) != len(clean_lines):
        return (None,)
    pairs = zip(raw_lines, clean_lines, strict=True)
    changed = tuple(line_no for line_no, (raw, clean) in enumerate(pairs, start=1) if raw != clean)
    return changed or (None,)


def _unicode_findings(ctx: SkillContext, item: ScannedFile) -> Iterator[LintFinding]:
    seen: set[tuple[int, HiddenKind]] = set()
    for hit in find_hidden_code_points(item.text):
        if (hit.line, hit.kind) in seen:
            continue
        seen.add((hit.line, hit.kind))
        message = ctx.scrubber.scrub(
            f"Hidden {hit.kind} Unicode code point U+{hit.code_point:04X} at column {hit.column}"
        )
        yield ctx.finding(
            "tier1", "error", f"hidden-unicode-{hit.kind}", message, item.rel, hit.line
        )


def _secret_findings(ctx: SkillContext, item: ScannedFile) -> Iterator[LintFinding]:
    for line_no in secret_hit_lines(item.text, ctx.scrubber):
        yield ctx.finding("tier1", "error", "secret-or-pii-detected", _M_HIT, item.rel, line_no)


def check_security(ctx: SkillContext) -> tuple[LintFinding, ...]:
    """Scan SKILL.md and companion text files; `evals/` suites belong to Tier 2."""
    return tuple(
        finding
        for item in ctx.files
        if item.state == "text" and not item.rel.startswith(EVALS_PREFIX)
        for finding in (*_unicode_findings(ctx, item), *_secret_findings(ctx, item))
    )
