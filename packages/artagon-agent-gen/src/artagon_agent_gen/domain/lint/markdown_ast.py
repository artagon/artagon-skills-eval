"""Pure CommonMark/GFM Markdown AST indexer and GFM heading slugger (markdown-it-py)."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from pathlib import PurePosixPath
from typing import Final

from markdown_it import MarkdownIt
from markdown_it.token import Token
from pydantic import StrictBool, StrictStr

from artagon_agent_gen.domain.base import FrozenModel
from artagon_agent_gen.domain.lint.models import LintSpan
from artagon_agent_gen.domain.primitives import NonNegativeInt
from artagon_agent_gen.shims.paths import validate_safe_rel_path

_EXTERNAL_SCHEME_RE: Final[re.Pattern[str]] = re.compile(
    r"\A(?:https?|mailto|tel|data|ftp|file|javascript):",
    re.IGNORECASE,
)
_FULL_OR_COLLAPSED_REF_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<!\\)\[([^\]\n]+)\]\[([^\]\n]*)\]"
)
_SHORTCUT_REF_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<!\\)(?<!\])\[([a-z0-9][a-z0-9_-]*[-_][a-z0-9_-]+)\](?!\s*[\(\[:])"
)


class MarkdownLink(FrozenModel):
    """Single resolved AST Markdown link extracted outside code spans and fences."""

    raw_href: StrictStr
    target_path: StrictStr
    anchor: StrictStr | None = None
    is_external: StrictBool = False
    span: LintSpan


class BrokenReferenceLink(FrozenModel):
    """Single unresolved Markdown reference link found outside code spans and links."""

    label: StrictStr
    raw_text: StrictStr
    span: LintSpan


class DocIndex(FrozenModel):
    """Indexed Markdown document headings, links, and unresolved reference links."""

    rel_path: StrictStr
    headings: frozenset[StrictStr] = frozenset()
    ordered_headings: tuple[StrictStr, ...] = ()
    links: tuple[MarkdownLink, ...] = ()
    broken_refs: tuple[BrokenReferenceLink, ...] = ()
    line_offset: NonNegativeInt = 0


def gfm_heading_slug(heading_text: str) -> str:
    """Compute a deterministic GitHub-Flavored Markdown heading anchor slug."""
    normalized = unicodedata.normalize("NFKC", heading_text).strip().lower()
    out: list[str] = []
    for ch in normalized:
        if ch in (" ", "-"):
            out.append("-")
            continue
        if ch == "_" or ch.isalnum() or unicodedata.category(ch).startswith(("L", "N", "M")):
            out.append(ch)
    return "".join(out)


def _unique_slug(base: str, counts: dict[str, int]) -> str:
    seen = counts.get(base, 0)
    counts[base] = seen + 1
    return base if seen == 0 else f"{base}-{seen}"


def _locate_needle(
    lines: Sequence[str],
    start_idx: int,
    end_idx: int,
    needle: str,
    line_offset: int,
    cursor_by_line: dict[int, int],
) -> LintSpan:
    lo = max(0, start_idx)
    hi = min(len(lines), max(end_idx, lo + 1))
    for idx in range(lo, hi):
        line_text = lines[idx]
        search_from = cursor_by_line.get(idx, 0)
        pos = line_text.find(needle, search_from)
        if pos < 0 and search_from > 0:
            pos = line_text.find(needle)
        if pos >= 0:
            cursor_by_line[idx] = pos + len(needle)
            return LintSpan(
                line=idx + 1 + line_offset,
                column=pos + 1,
                end_line=idx + 1 + line_offset,
                end_column=pos + len(needle) + 1,
            )
    return LintSpan(line=lo + 1 + line_offset, column=1)


_PCT_HEX_RE: Final[re.Pattern[str]] = re.compile(r"(?:%[0-9A-Fa-f]{2})+")


def _decode_pct_match(match: re.Match[str]) -> str:
    raw = bytes.fromhex(match.group(0).replace("%", ""))
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return match.group(0)


def _percent_unquote(text: str) -> str:
    return _PCT_HEX_RE.sub(_decode_pct_match, text) if "%" in text else text


def _split_href(raw_href: str) -> tuple[str, str | None, bool]:
    cleaned = raw_href.strip()
    if cleaned.startswith("<") and cleaned.endswith(">"):
        cleaned = cleaned[1:-1].strip()
    if not cleaned:
        return "", None, False
    if _EXTERNAL_SCHEME_RE.match(cleaned) is not None or cleaned.startswith("//"):
        return cleaned, None, True
    before_hash, has_hash, raw_anchor = cleaned.partition("#")
    anchor = (
        _percent_unquote(raw_anchor).strip().lower() if has_hash and raw_anchor.strip() else None
    )
    path_only = _percent_unquote(before_hash.split("?", 1)[0]).strip()
    return path_only, anchor, False


def _extract_inline_text(children: Sequence[Token]) -> str:
    parts: list[str] = []
    for child in children:
        if child.type in ("text", "code_inline"):
            parts.append(child.content)
        elif child.type in ("softbreak", "hardbreak"):
            parts.append(" ")
    return "".join(parts)


def _collect_broken_refs(
    text: str,
    lines: Sequence[str],
    line_range: tuple[int, int],
    line_offset: int,
    cursor_by_line: dict[int, int],
    out: list[BrokenReferenceLink],
) -> None:
    covered: list[tuple[int, int]] = []
    for match in _FULL_OR_COLLAPSED_REF_RE.finditer(text):
        covered.append((match.start(), match.end()))
        label = (match.group(2) or match.group(1)).strip()
        raw = match.group(0)
        span = _locate_needle(lines, line_range[0], line_range[1], raw, line_offset, cursor_by_line)
        out.append(BrokenReferenceLink(label=label, raw_text=raw, span=span))
    for match in _SHORTCUT_REF_RE.finditer(text):
        if any(lo <= match.start() < hi for lo, hi in covered):
            continue
        raw = match.group(0)
        span = _locate_needle(lines, line_range[0], line_range[1], raw, line_offset, cursor_by_line)
        out.append(BrokenReferenceLink(label=match.group(1).strip(), raw_text=raw, span=span))


def _scan_inline_children(
    children: Sequence[Token],
    lines: Sequence[str],
    line_range: tuple[int, int],
    line_offset: int,
    cursor_by_line: dict[int, int],
    links_out: list[MarkdownLink],
    broken_out: list[BrokenReferenceLink],
) -> None:
    link_depth = 0
    for child in children:
        if child.type == "link_open":
            link_depth += 1
            href_val = child.attrGet("href")
            raw_href = str(href_val) if href_val is not None else ""
            target_path, anchor, is_ext = _split_href(raw_href)
            span = _locate_needle(
                lines, line_range[0], line_range[1], raw_href or "[", line_offset, cursor_by_line
            )
            links_out.append(
                MarkdownLink(
                    raw_href=raw_href,
                    target_path=target_path,
                    anchor=anchor,
                    is_external=is_ext,
                    span=span,
                )
            )
        elif child.type == "link_close":
            link_depth = max(0, link_depth - 1)
        elif child.type == "text" and link_depth == 0:
            _collect_broken_refs(
                child.content, lines, line_range, line_offset, cursor_by_line, broken_out
            )


def index_markdown_document(
    text: str,
    *,
    rel_path: str,
    line_offset: int = 0,
) -> DocIndex:
    """Parse Markdown into a DocIndex suppressing inline, fenced, and indented code spans."""
    parser = MarkdownIt("commonmark", {"html": False})
    tokens = parser.parse(text)
    lines = text.splitlines()
    heading_counts: dict[str, int] = {}
    ordered_headings: list[str] = []
    links: list[MarkdownLink] = []
    broken_refs: list[BrokenReferenceLink] = []
    cursor_by_line: dict[int, int] = {}
    in_heading = False

    for tok in tokens:
        if tok.type == "heading_open":
            in_heading = True
        elif tok.type == "heading_close":
            in_heading = False
        elif tok.type == "inline" and tok.children:
            line_range = (tok.map[0], tok.map[1]) if tok.map else (0, len(lines))
            if in_heading:
                slug = gfm_heading_slug(_extract_inline_text(tok.children))
                if slug:
                    ordered_headings.append(_unique_slug(slug, heading_counts))
            _scan_inline_children(
                tok.children,
                lines,
                line_range,
                line_offset,
                cursor_by_line,
                links,
                broken_refs,
            )

    return DocIndex(
        rel_path=rel_path,
        headings=frozenset(ordered_headings),
        ordered_headings=tuple(ordered_headings),
        links=tuple(links),
        broken_refs=tuple(broken_refs),
        line_offset=line_offset,
    )


def _apply_rel_segment(parts: list[str], seg: str) -> bool:
    if seg in ("", "."):
        return True
    if seg == "..":
        if not parts:
            return False
        _ = parts.pop()
        return True
    parts.append(seg)
    return True


def resolve_confined_rel_link(source_rel_path: str, target_path: str) -> str | None:
    """Resolve a relative Markdown target lexically inside root; return None if it escapes."""
    if not target_path:
        return source_rel_path
    if target_path.startswith("/") or "\\" in target_path:
        return None
    parts = [seg for seg in PurePosixPath(source_rel_path).parent.parts if seg != "."]
    for seg in target_path.split("/"):
        if not _apply_rel_segment(parts, seg):
            return None
    if not parts:
        return None
    try:
        return validate_safe_rel_path("/".join(parts))
    except ValueError:
        return None


__all__ = [
    "BrokenReferenceLink",
    "DocIndex",
    "MarkdownLink",
    "gfm_heading_slug",
    "index_markdown_document",
    "resolve_confined_rel_link",
]
