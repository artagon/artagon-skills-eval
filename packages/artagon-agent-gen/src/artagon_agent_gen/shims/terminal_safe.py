"""Pure terminal-safe text and JSON rendering (no OS I/O, stdlib only).

Escape contract for :func:`sanitize_terminal_text` (Python-literal style, reversible):

- ``\\`` becomes ``\\\\`` so every backslash in the output starts an escape.
- A dangerous code point ``cp`` becomes ``\\xHH`` when ``cp <= 0xFF``, ``\\uHHHH`` when
  ``cp <= 0xFFFF``, and ``\\UHHHHHHHH`` otherwise (lowercase hex, fixed width).
- LF (U+000A) and TAB (U+0009) pass through unchanged.

Dangerous code points: C0 controls except LF/TAB, DEL, C1 (U+0080..U+009F, includes ESC-free
CSI U+009B), ESC, bidi controls and marks, zero-width characters, U+2028/U+2029, Unicode Tags,
variation selectors, and lone surrogates.
"""

from __future__ import annotations

import json
import re
from typing import Final, final

_DANGEROUS_RANGES: Final[tuple[tuple[int, int], ...]] = (
    (0x0000, 0x0008),  # C0 controls before TAB
    (0x000B, 0x001F),  # C0 controls after LF (VT, FF, CR, ..., ESC 0x1B, ...)
    (0x007F, 0x009F),  # DEL + C1 controls
    (0x061C, 0x061C),  # ARABIC LETTER MARK
    (0x200B, 0x200F),  # ZWSP, ZWNJ, ZWJ, LRM, RLM
    (0x2028, 0x2029),  # LINE / PARAGRAPH SEPARATOR
    (0x202A, 0x202E),  # LRE, RLE, PDF, LRO, RLO
    (0x2066, 0x2069),  # LRI, RLI, FSI, PDI
    (0xD800, 0xDFFF),  # lone surrogates
    (0xFE00, 0xFE0F),  # variation selectors
    (0xFEFF, 0xFEFF),  # ZERO WIDTH NO-BREAK SPACE / BOM
    (0xE0000, 0xE007F),  # Unicode Tags
    (0xE0100, 0xE01EF),  # variation selectors supplement
)


def _build_pattern(ranges: tuple[tuple[int, int], ...]) -> re.Pattern[str]:
    parts = ["\\\\"]
    parts.extend(f"\\U{lo:08x}-\\U{hi:08x}" for lo, hi in ranges)
    return re.compile("[" + "".join(parts) + "]")


_ESCAPE_RE: Final[re.Pattern[str]] = _build_pattern(_DANGEROUS_RANGES)


def is_dangerous_codepoint(codepoint: int) -> bool:
    """Return True when ``codepoint`` must never reach a terminal unescaped."""
    return any(lo <= codepoint <= hi for lo, hi in _DANGEROUS_RANGES)


def _escape_char(char: str) -> str:
    if char == "\\":
        return "\\\\"
    codepoint = ord(char)
    if codepoint <= 0xFF:
        return f"\\x{codepoint:02x}"
    if codepoint <= 0xFFFF:
        return f"\\u{codepoint:04x}"
    return f"\\U{codepoint:08x}"


def _escape_match(match: re.Match[str]) -> str:
    return _escape_char(match.group(0))


def sanitize_terminal_text(text: str) -> str:
    """Escape backslashes and every dangerous code point; return ``text`` itself if clean."""
    if _ESCAPE_RE.search(text) is None:
        return text
    return _ESCAPE_RE.sub(_escape_match, text)


_MINT_TOKEN: Final[object] = object()


@final
class TerminalSafe:
    """Immutable wrapper proving its text went through :func:`sanitize_terminal_text`.

    Build instances only with :meth:`TerminalSafe.of`; the constructor rejects callers
    that do not hold the private mint token.
    """

    __slots__ = ("_text",)
    _text: str

    def __init__(self, text: str, mint_token: object) -> None:
        if mint_token is not _MINT_TOKEN:
            raise TypeError("TerminalSafe must be created with TerminalSafe.of(text)")
        object.__setattr__(self, "_text", text)

    @classmethod
    def of(cls, text: str) -> TerminalSafe:
        """Sanitize ``text`` and wrap the result."""
        return cls(sanitize_terminal_text(text), _MINT_TOKEN)

    @property
    def text(self) -> str:
        """Return the sanitized text."""
        return self._text

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError(f"TerminalSafe is immutable; cannot set {name!r}")

    def __delattr__(self, name: str) -> None:
        raise AttributeError(f"TerminalSafe is immutable; cannot delete {name!r}")

    def __str__(self) -> str:
        return self._text

    def __repr__(self) -> str:
        return f"TerminalSafe({self._text!r})"

    def __eq__(self, other: object) -> bool:
        return isinstance(other, TerminalSafe) and self._text == other._text

    def __hash__(self) -> int:
        return hash((TerminalSafe, self._text))


# JSON structure is pure ASCII, so every match below sits inside a string literal.
_JSON_NON_ASCII_RE: Final[re.Pattern[str]] = re.compile("[^\\x00-\\x7e]")
_SURROGATE_RE: Final[re.Pattern[str]] = re.compile("[\\ud800-\\udfff]")


def _json_u_escape(match: re.Match[str]) -> str:
    codepoint = ord(match.group(0))
    if codepoint <= 0xFFFF:
        return f"\\u{codepoint:04x}"
    offset = codepoint - 0x10000
    return f"\\u{0xD800 | (offset >> 10):04x}\\u{0xDC00 | (offset & 0x3FF):04x}"


def dumps_terminal_safe_json(
    value: object,
    *,
    indent: int | None = 2,
    sort_keys: bool = True,
) -> str:
    """Serialize ``value`` as deterministic, pure-printable-ASCII JSON (no trailing newline).

    Output is byte-identical to ``json.dumps(..., ensure_ascii=True, allow_nan=False)``: every
    non-ASCII character, DEL (``\\u007f``), and all C0 controls become lowercase ``\\uXXXX``;
    astral characters become RFC 8259 section 7 UTF-16 surrogate pairs. Output round-trips
    through :func:`json.loads`.

    Raises:
        ValueError: for NaN/infinity, or for any string holding a surrogate code point
            (U+D800..U+DFFF). Such strings cannot round-trip: ``"\\ud800\\udc00"`` would decode
            as U+10000 (RFC 8259 section 8.2).
    """
    rendered = json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=sort_keys,
        indent=indent,
    )
    if _SURROGATE_RE.search(rendered) is not None:
        raise ValueError("surrogate code points U+D800..U+DFFF are not JSON round-trip safe")
    return _JSON_NON_ASCII_RE.sub(_json_u_escape, rendered)


__all__ = [
    "TerminalSafe",
    "dumps_terminal_safe_json",
    "is_dangerous_codepoint",
    "sanitize_terminal_text",
]
