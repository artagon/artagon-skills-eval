"""Differential glob tests (Hypothesis + independent regex oracle) and pure shims tests."""

from __future__ import annotations

import json
import re
import sys
from pathlib import PurePosixPath

import pytest
from hypothesis import given, strategies as st

from artagon_agent_gen.shims.glob import match_glob, match_hook_path, normalize_posix_path
from artagon_agent_gen.shims.parsing import (
    DuplicateJsonKeyError,
    FrontmatterSplitError,
    loads_json_unique_keys,
    split_frontmatter,
)
from artagon_agent_gen.shims.paths import (
    collision_key,
    is_loopback_host,
    redact_url_secrets,
    validate_loopback_or_https_url,
    validate_path_template,
    validate_safe_rel_path,
)


def _parse_char_class(pat: str, idx: int) -> tuple[str, int]:
    length = len(pat)
    end = idx + 1
    if end < length and pat[end] == "!":
        end += 1
    if end < length and pat[end] == "]":
        end += 1
    while end < length and pat[end] != "]":
        end += 1
    if end >= length:
        return re.escape("["), idx + 1
    body = pat[idx + 1 : end]
    if body.startswith("!"):
        body = "^/" + body[1:]
    body = body.replace("\\", "\\\\")
    return f"(?!/)([{body}])", end + 1


def _segment_glob_to_regex(pat: str) -> str:
    """Translate a single non-slash glob segment to a Python regex matching within [^/]."""
    out: list[str] = []
    idx = 0
    while idx < len(pat):
        ch = pat[idx]
        if ch == "*":
            out.append("[^/]*")
            idx += 1
        elif ch == "?":
            out.append("[^/]")
            idx += 1
        elif ch == "[":
            piece, idx = _parse_char_class(pat, idx)
            out.append(piece)
        else:
            out.append(re.escape(ch))
            idx += 1
    return "".join(out)


def _collapse_double_stars(pattern: str) -> list[str]:
    collapsed: list[str] = []
    for seg in pattern.split("/"):
        if seg == "**" and collapsed and collapsed[-1] == "**":
            continue
        collapsed.append(seg)
    return collapsed


def _segment_regex_piece(collapsed: list[str], idx: int) -> str:
    seg = collapsed[idx]
    if seg == "**":
        if idx == 0:
            return "(?:[^/]+/)*"
        if idx == len(collapsed) - 1:
            return "(?:/.*)?"
        return "/(?:[^/]+/)*"
    prefix = "/" if (idx > 0 and collapsed[idx - 1] != "**") else ""
    return prefix + _segment_glob_to_regex(seg)


def _independent_regex_oracle(path: str, pattern: str) -> bool:
    """Independent NFA/regex reference oracle for the [ASTRA-6] glob language spec."""
    if not path or not pattern or path.startswith("/") != pattern.startswith("/"):
        return False
    collapsed = _collapse_double_stars(pattern)
    if collapsed == ["**"]:
        return True
    parts = [_segment_regex_piece(collapsed, idx) for idx in range(len(collapsed))]
    compiled = re.compile(r"\A" + "".join(parts) + r"\Z", re.DOTALL)
    return compiled.match(path) is not None


_SEG_ALPHABET = "abc01.-_"
_PATH_SEG_ST = st.text(alphabet=_SEG_ALPHABET, min_size=1, max_size=5)
_PAT_ATOM_ST = st.sampled_from(["a", "b", "c", "0", ".", "*", "?", "[ab]", "[!a]", "a*", "*.pem"])
_PAT_SEG_ST = st.one_of(
    st.just("**"),
    st.lists(_PAT_ATOM_ST, min_size=1, max_size=3).map("".join),
)
_REL_PATH_ST = st.lists(_PATH_SEG_ST, min_size=1, max_size=4).map("/".join)
_GLOB_PAT_ST = st.lists(_PAT_SEG_ST, min_size=1, max_size=4).map("/".join)


@pytest.mark.parametrize(
    ("path", "pattern", "expected"),
    [
        pytest.param("a", "a/**", True, id="trailing-doublestar-matches-parent"),
        pytest.param("a/b", "a/**", True, id="trailing-doublestar-matches-child"),
        pytest.param("a/b/c", "a/**", True, id="trailing-doublestar-matches-nested"),
        pytest.param("ab", "a/**", False, id="trailing-doublestar-rejects-prefix-collision"),
        pytest.param("secret.pem", "**/*.pem", True, id="leading-doublestar-matches-root"),
        pytest.param("a/b/key.pem", "**/*.pem", True, id="leading-doublestar-matches-nested"),
        pytest.param("a/b/key.pem.bak", "**/*.pem", False, id="leading-doublestar-suffix-exact"),
        pytest.param("a/b", "*", False, id="single-star-never-crosses-slash"),
        pytest.param("a/b", "a/*", True, id="single-star-matches-single-segment"),
        pytest.param("a/b/c", "a/*", False, id="single-star-rejects-deeper-segment"),
        pytest.param("a/b", "a/**/b", True, id="middle-doublestar-matches-zero-segments"),
        pytest.param("a/x/y/b", "a/**/b", True, id="middle-doublestar-matches-many-segments"),
        pytest.param(".git", ".git/**", True, id="dotgit-parent-denied"),
        pytest.param(".git/config", ".git/**", True, id="dotgit-child-denied"),
        pytest.param(".github/ci.yml", ".git/**", False, id="dotgithub-not-dotgit"),
        pytest.param("", "**", False, id="empty-path-never-matches"),
        pytest.param("a", "", False, id="empty-pattern-never-matches"),
        pytest.param("/a/b", "**", False, id="absolute-path-rejected-by-relative-pattern"),
    ],
)
def test_match_glob_pinned_semantics(path: str, pattern: str, expected: bool) -> None:
    assert match_glob(path, pattern) is expected
    assert _independent_regex_oracle(path, pattern) is expected


@given(path=_REL_PATH_ST, pattern=_GLOB_PAT_ST)
def test_match_glob_differential_against_independent_regex_oracle(
    path: str,
    pattern: str,
) -> None:
    actual = match_glob(path, pattern)
    expected = _independent_regex_oracle(path, pattern)
    assert actual is expected
    # On Python 3.13+, verify agreement with PurePosixPath.full_match on the shared subset
    # (excluding patterns ending with '/**' where PurePosixPath differs by design [ASTRA-6],
    # and patterns with '.'/empty segments, which PurePosixPath normalizes away).
    lexical_segments = all(seg not in {"", "."} for seg in pattern.split("/"))
    if (
        sys.version_info >= (3, 13)
        and not pattern.endswith("/**")
        and pattern != "**"
        and lexical_segments
    ):
        assert actual is PurePosixPath(path).full_match(pattern)


@pytest.mark.parametrize(
    "valid_path",
    [
        pytest.param("a", id="single-file"),
        pytest.param("a/b/c.txt", id="nested-file"),
        pytest.param(".claude/agents/reviewer.md", id="dotdir-agent"),
        pytest.param("dir-1/file_2.toml", id="hyphen-underscore"),
    ],
)
def test_validate_safe_rel_path_accepts_clean_paths(valid_path: str) -> None:
    assert validate_safe_rel_path(valid_path) == valid_path


@pytest.mark.parametrize(
    "bad_path",
    [
        pytest.param("", id="empty"),
        pytest.param("/etc/passwd", id="leading-slash"),
        pytest.param("\\windows\\path", id="leading-backslash"),
        pytest.param("a\\b", id="embedded-backslash"),
        pytest.param("~/.claude/settings.json", id="leading-tilde"),
        pytest.param(".", id="single-dot"),
        pytest.param("..", id="double-dot"),
        pytest.param("a/../b", id="parent-traversal"),
        pytest.param("a/./b", id="dot-segment"),
        pytest.param("a//b", id="empty-segment"),
        pytest.param("a/", id="trailing-slash"),
        pytest.param("a\x00b", id="nul-byte"),
        pytest.param("a\nb", id="newline"),
        pytest.param("a\rb", id="carriage-return"),
        pytest.param("a\tb", id="tab"),
        pytest.param("a\x7fb", id="del-char"),
        pytest.param("a\ud800b", id="utf16-surrogate"),
        pytest.param("https://example.com/a", id="https-uri"),
        pytest.param("file:///etc/passwd", id="file-uri"),
        pytest.param("file:secret.txt", id="file-scheme-no-slashes"),
        pytest.param("C:secret.txt", id="windows-drive"),
        pytest.param("C:/Users/secret", id="windows-drive-slash"),
        pytest.param("sub/D:file.txt", id="nested-windows-drive"),
    ],
)
def test_validate_safe_rel_path_rejects_unsafe_without_leaking_input(bad_path: str) -> None:
    if bad_path in ("", ".", ".."):
        canary_path = bad_path
    elif bad_path.endswith("/"):
        canary_path = f"{bad_path[:-1]}CANARY_PATH_TOKEN/"
    else:
        canary_path = f"{bad_path}CANARY_PATH_TOKEN"
    with pytest.raises(ValueError, match=r".+") as exc_info:
        validate_safe_rel_path(canary_path)
    assert "CANARY_PATH_TOKEN" not in str(exc_info.value)


def test_collision_key_normalizes_apfs_case_and_nfc() -> None:
    assert collision_key(7, 42, "README.md") == collision_key(7, 42, "readme.md")
    nfc = "caf\u00e9.md"
    nfd = "cafe\u0301.md"
    assert nfc != nfd
    assert collision_key(7, 42, nfc) == collision_key(7, 42, nfd)
    assert collision_key(7, 42, "a.md") != collision_key(7, 43, "a.md")
    assert collision_key(8, 42, "a.md") != collision_key(7, 42, "a.md")


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        pytest.param("localhost", True, id="localhost"),
        pytest.param("LOCALHOST", True, id="localhost-upper"),
        pytest.param("127.0.0.1", True, id="ipv4-loopback"),
        pytest.param("127.0.1.9", True, id="ipv4-loopback-block"),
        pytest.param("::1", True, id="ipv6-loopback"),
        pytest.param("[::1]", True, id="ipv6-bracketed-loopback"),
        pytest.param("0.0.0.0", False, id="wildcard-ipv4"),  # noqa: S104
        pytest.param("192.168.1.1", False, id="lan-ipv4"),
        pytest.param("example.com", False, id="public-domain"),
        pytest.param("", False, id="empty-host"),
    ],
)
def test_is_loopback_host(host: str, expected: bool) -> None:
    assert is_loopback_host(host) is expected


@pytest.mark.parametrize(
    "good_url",
    [
        pytest.param("https://mcp.example.com/v1", id="https-remote"),
        pytest.param("http://localhost:8080/mcp", id="http-localhost"),
        pytest.param("http://127.0.0.1:9000/sse", id="http-127"),
        pytest.param("http://[::1]:8080/mcp", id="http-ipv6-loopback"),
    ],
)
def test_validate_loopback_or_https_url_accepts_valid(good_url: str) -> None:
    assert validate_loopback_or_https_url(good_url) == good_url


@pytest.mark.parametrize(
    "bad_url",
    [
        pytest.param("http://example.com/CANARY_URL", id="insecure-http"),
        pytest.param("http://0.0.0.0:8080/CANARY_URL", id="non-loopback-wildcard"),
        pytest.param("https://user:CANARY_URL@example.com/v1", id="userinfo-credentials"),
        pytest.param("https://example.com/v1#CANARY_URL", id="url-fragment"),
        pytest.param("https://example.com/CANARY_URL with space", id="whitespace"),
        pytest.param("https://example.com:99999/CANARY_URL", id="invalid-port"),
        pytest.param("ftp://example.com/CANARY_URL", id="wrong-scheme"),
        pytest.param("https:///CANARY_URL", id="missing-host"),
    ],
)
def test_validate_loopback_or_https_url_rejects_without_leaking(bad_url: str) -> None:
    with pytest.raises(ValueError, match=r".+") as exc_info:
        validate_loopback_or_https_url(bad_url)
    assert "CANARY_URL" not in str(exc_info.value)


def test_validate_path_template_accepts_portable_and_rejects_unsafe() -> None:
    assert validate_path_template("~/.claude/settings.json") == "~/.claude/settings.json"
    assert (
        validate_path_template("${XDG_CONFIG_HOME}/claude/settings.json")
        == "${XDG_CONFIG_HOME}/claude/settings.json"
    )
    for bad in (
        "",
        "a\\b",
        "~",
        "~/../etc/passwd",
        "C:/foo/bar",
        "/Users/alice/.claude/settings.json",
    ):
        with pytest.raises(ValueError, match=r".+"):
            validate_path_template(bad)
    assert redact_url_secrets("not-a-url") == "not-a-url"
    assert (
        redact_url_secrets("https://example.com/v1?bare_token")
        == "https://example.com/v1?<redacted>"
    )
    assert redact_url_secrets("https://example.com/v1") == "https://example.com/v1"


def test_loads_json_unique_keys_rejects_duplicates_and_non_finite() -> None:
    parsed = loads_json_unique_keys('{"a": 1, "ratio": 1.5, "nested": {"b": [true, null, "x"]}}')
    assert parsed == {"a": 1, "ratio": 1.5, "nested": {"b": [True, None, "x"]}}

    with pytest.raises(DuplicateJsonKeyError) as dup_exc:
        loads_json_unique_keys('{"outer": {"SECRET_DUP": 1, "SECRET_DUP": 2}}')
    assert "SECRET_DUP" not in str(dup_exc.value)

    for bad_const in ("NaN", "Infinity", "-Infinity", "1e400", "-1e400"):
        with pytest.raises(ValueError, match=r".+"):
            loads_json_unique_keys(f'{{"val": {bad_const}}}')

    with pytest.raises(json.JSONDecodeError):
        loads_json_unique_keys("{bad json")


def test_split_frontmatter_valid_and_error_cases() -> None:
    fm, body = split_frontmatter("---\nname: demo\n---\n\nHello world\n")
    assert fm == "name: demo"
    assert body == "Hello world\n"

    with pytest.raises(FrontmatterSplitError):
        split_frontmatter("---\r\nname: demo\r\n---\r\nBody")
    with pytest.raises(FrontmatterSplitError):
        split_frontmatter("no delimiter\n---\n")
    with pytest.raises(FrontmatterSplitError):
        split_frontmatter("---\nname: demo\nno closing delimiter")


def test_match_hook_path_normalizes_and_matches_absolute_paths_with_cwd_and_doublestar() -> None:
    """F1 parity: absolute Claude tool paths match **/.env* and cwd-relative secrets/**."""
    assert normalize_posix_path("/work//proj/sub/../.env") == "/work/proj/.env"
    assert normalize_posix_path("a/./b/../.env") == "a/.env"
    assert match_hook_path("/work/proj/.env", "**/.env*") is True
    assert match_hook_path("/work/proj/a/.env.local", "**/.env*") is True
    assert match_hook_path("/work/proj/secrets/prod.key", "secrets/**", cwd="/work/proj") is True
    assert (
        match_hook_path("/work/proj/sub/../secrets/prod.key", "secrets/**", cwd="/work/proj")
        is True
    )
    assert match_hook_path("/other/place/secrets/prod.key", "secrets/**", cwd="/work/proj") is False
    assert match_hook_path("/work/proj/src/app.py", "**/.env*", cwd="/work/proj") is False
