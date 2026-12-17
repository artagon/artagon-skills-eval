"""Tests for the pure terminal-safe shim: escaping table, properties, JSON, and purity."""

from __future__ import annotations

import ast
import json
import math
import re
import subprocess
import sys
from pathlib import Path
from typing import Final

import pytest
from hypothesis import given, strategies as st

from artagon_agent_gen.shims import terminal_safe
from artagon_agent_gen.shims.terminal_safe import (
    TerminalSafe,
    dumps_terminal_safe_json,
    is_dangerous_codepoint,
    sanitize_terminal_text,
)

# Independent oracle: explicit spec code points, maintained separately from the module ranges.
_ORACLE_CLASSES: Final[dict[str, tuple[int, ...]]] = {
    "c0": (*range(0x00, 0x09), *range(0x0B, 0x20)),
    "del": (0x7F,),
    "c1": tuple(range(0x80, 0xA0)),
    "bidi": (0x200E, 0x200F, 0x061C, *range(0x202A, 0x202F), *range(0x2066, 0x206A)),
    "zero_width": (0x200B, 0x200C, 0x200D, 0xFEFF),
    "tags": tuple(range(0xE0000, 0xE0080)),
    "variation_selectors": (*range(0xFE00, 0xFE10), *range(0xE0100, 0xE01F0)),
    "line_separators": (0x2028, 0x2029),
    "surrogates": tuple(range(0xD800, 0xE000)),
}
_ORACLE: Final[frozenset[int]] = frozenset(cp for cps in _ORACLE_CLASSES.values() for cp in cps)
_ESCAPE_TOKEN_RE: Final[re.Pattern[str]] = re.compile(
    r"\\(\\|x[0-9a-f]{2}|u[0-9a-f]{4}|U[0-9a-f]{8})"
)
_SAMPLES: Final[tuple[str, ...]] = (
    *(chr(cp) for cp in sorted(_ORACLE)[::7]),
    "\\",
    "\n",
    "\t",
    "\x1b",
)

# st.characters() never yields surrogates (Cs), so draw lone surrogates explicitly.
_any_char = st.one_of(
    st.characters(codec=None, exclude_categories=()),
    st.integers(min_value=0xD800, max_value=0xDFFF).map(chr),
    st.sampled_from(_SAMPLES),
)
_any_text = st.text(alphabet=_any_char)
_scalar_text = st.text(alphabet=_any_char.filter(lambda char: not 0xD800 <= ord(char) <= 0xDFFF))
_json_leaf = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(),
    st.floats(allow_nan=False, allow_infinity=False),
    _scalar_text,
)
_json_value = st.recursive(
    _json_leaf,
    lambda children: st.one_of(
        st.lists(children, max_size=4),
        st.dictionaries(_scalar_text, children, max_size=4),
    ),
    max_leaves=12,
)


def _expected_escape(codepoint: int) -> str:
    if codepoint <= 0xFF:
        return f"\\x{codepoint:02x}"
    if codepoint <= 0xFFFF:
        return f"\\u{codepoint:04x}"
    return f"\\U{codepoint:08x}"


def _unescape(token: re.Match[str]) -> str:
    body = token.group(1)
    return "\\" if body == "\\" else chr(int(body[1:], 16))


def _decode(sanitized: str) -> str:
    return _ESCAPE_TOKEN_RE.sub(_unescape, sanitized)


@pytest.mark.parametrize("name", sorted(_ORACLE_CLASSES))
def test_every_dangerous_class_is_escaped(name: str) -> None:
    for codepoint in _ORACLE_CLASSES[name]:
        char = chr(codepoint)
        assert sanitize_terminal_text(f"a{char}b") == f"a{_expected_escape(codepoint)}b"
        assert is_dangerous_codepoint(codepoint)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("\x1b]52;c;ZXZpbA==\x07", "\\x1b]52;c;ZXZpbA==\\x07"),
        ("\x1b[31mred\x1b[0m", "\\x1b[31mred\\x1b[0m"),
        ("\x9b2J", "\\x9b2J"),
        ("x\x7fy", "x\\x7fy"),
        ("\r\n", "\\x0d\n"),
        ("abc\u202edef", "abc\\u202edef"),
        ("\U000e0001tag", "\\U000e0001tag"),
        ("\ufe0f\U000e0100", "\\ufe0f\\U000e0100"),
        ("\ud800", "\\ud800"),
        ("\u2028\u2029", "\\u2028\\u2029"),
        ("C:\\temp\\x1b", "C:\\\\temp\\\\x1b"),
    ],
)
def test_known_attack_strings(raw: str, expected: str) -> None:
    assert sanitize_terminal_text(raw) == expected
    assert _decode(expected) == raw


@pytest.mark.parametrize("text", ["", "plain ascii", "line1\nline2\tcol", "café ☃ 😀 中文"])
def test_clean_text_fast_path_returns_same_object(text: str) -> None:
    assert sanitize_terminal_text(text) is text


def test_lf_and_tab_preserved_and_not_flagged() -> None:
    assert sanitize_terminal_text("a\nb\tc") == "a\nb\tc"
    assert not is_dangerous_codepoint(0x0A)
    assert not is_dangerous_codepoint(0x09)


def test_module_ranges_match_oracle_over_whole_codespace() -> None:
    mismatches = [
        cp for cp in range(sys.maxunicode + 1) if is_dangerous_codepoint(cp) != (cp in _ORACLE)
    ]
    assert mismatches == []


@given(_any_text)
def test_sanitized_output_never_contains_dangerous_codepoints(text: str) -> None:
    sanitized = sanitize_terminal_text(text)
    assert not any(ord(char) in _ORACLE for char in sanitized)


@given(_any_text)
def test_sanitize_is_lossless(text: str) -> None:
    assert _decode(sanitize_terminal_text(text)) == text


@given(_any_text)
def test_sanitize_is_identity_on_clean_input(text: str) -> None:
    clean = "".join(char for char in text if ord(char) not in _ORACLE and char != "\\")
    assert sanitize_terminal_text(clean) == clean


def test_terminal_safe_wraps_sanitized_text() -> None:
    safe = TerminalSafe.of("hi\x1b[2J")
    assert str(safe) == "hi\\x1b[2J"
    assert safe.text == "hi\\x1b[2J"
    assert safe == TerminalSafe.of("hi\x1b[2J")
    assert hash(safe) == hash(TerminalSafe.of("hi\x1b[2J"))
    assert safe != "hi\\x1b[2J"
    assert repr(safe) == "TerminalSafe('hi\\\\x1b[2J')"


def test_terminal_safe_rejects_direct_construction() -> None:
    with pytest.raises(TypeError, match=r"TerminalSafe\.of"):
        TerminalSafe("\x1b", object())


def test_terminal_safe_is_immutable() -> None:
    safe = TerminalSafe.of("x")
    for attr in ("_text", "other"):
        with pytest.raises(AttributeError, match="immutable"):
            setattr(safe, attr, "\x1b")
        with pytest.raises(AttributeError, match="immutable"):
            delattr(safe, attr)
    assert str(safe) == "x"


_JSON_ORACLE: Final[list[int]] = [cp for cp in sorted(_ORACLE) if not 0xD800 <= cp <= 0xDFFF]


@pytest.mark.parametrize("codepoint", [*_JSON_ORACLE[::97], 0x7F, 0x85, 0x9B, 0xFEFF])
def test_json_escapes_dangerous_codepoints_as_u_escapes(codepoint: int) -> None:
    rendered = dumps_terminal_safe_json(chr(codepoint), indent=None)
    if codepoint <= 0xFFFF:
        assert rendered == f'"\\u{codepoint:04x}"'
    assert json.loads(rendered) == chr(codepoint)


@pytest.mark.parametrize(
    "value",
    [
        chr(0xD800),
        chr(0xDFFF),
        chr(0xD800) + chr(0xDC00),
        {chr(0xDC00): 1},
        ["ok", chr(0xD83D)],
    ],
)
def test_json_rejects_surrogate_code_points(value: object) -> None:
    with pytest.raises(ValueError, match="surrogate"):
        dumps_terminal_safe_json(value)


@given(_json_value)
def test_json_matches_stdlib_ensure_ascii(value: object) -> None:
    for indent in (None, 2):
        expected = json.dumps(value, ensure_ascii=True, sort_keys=True, indent=indent)
        assert dumps_terminal_safe_json(value, indent=indent) == expected


def test_json_del_is_escaped() -> None:
    assert dumps_terminal_safe_json({"k": "a\x7fb"}, indent=None) == '{"k": "a\\u007fb"}'


def test_json_astral_char_is_exact_surrogate_pair() -> None:
    assert dumps_terminal_safe_json("\U0001f600", indent=None) == '"\\ud83d\\ude00"'
    assert dumps_terminal_safe_json("\U000e0001", indent=None) == '"\\udb40\\udc01"'


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_json_rejects_non_finite_floats(bad: float) -> None:
    with pytest.raises(ValueError, match="JSON compliant"):
        dumps_terminal_safe_json({"x": bad})


def test_json_is_deterministic_and_has_no_trailing_newline() -> None:
    rendered = dumps_terminal_safe_json({"b": 1, "a": [1, 2]})
    assert rendered == '{\n  "a": [\n    1,\n    2\n  ],\n  "b": 1\n}'
    assert dumps_terminal_safe_json({"b": 1, "a": 2}, sort_keys=False, indent=None) == (
        '{"b": 1, "a": 2}'
    )


@given(_json_value)
def test_json_round_trips_and_is_printable_ascii(value: object) -> None:
    rendered = dumps_terminal_safe_json(value)
    assert json.loads(rendered) == value
    assert all(0x20 <= ord(char) <= 0x7E or char == "\n" for char in rendered)
    assert not rendered.endswith("\n")
    assert dumps_terminal_safe_json(value) == rendered


def _imported_roots(source: str) -> set[str]:
    roots: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            roots.add(node.module.split(".")[0])
    return roots


def test_shim_imports_only_pure_stdlib() -> None:
    source = Path(terminal_safe.__file__).read_text(encoding="utf-8")
    roots = _imported_roots(source)
    assert roots <= set(sys.stdlib_module_names)
    assert roots <= {"__future__", "json", "re", "typing"}


def test_shim_import_pulls_in_no_third_party_modules() -> None:
    code = (
        "import sys, artagon_agent_gen.shims; before = set(sys.modules); "
        "import artagon_agent_gen.shims.terminal_safe; "
        "new = {m.split('.')[0] for m in set(sys.modules) - before}; "
        "print(sorted(new - set(sys.stdlib_module_names) - {'artagon_agent_gen'}))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], check=True, capture_output=True, text=True
    )
    assert result.stdout.strip() == "[]"
