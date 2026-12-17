"""Pure secret redaction for MCP configs, CLI args, URLs, headers, and unified diffs."""

from __future__ import annotations

import difflib
import json
import re
from collections.abc import Mapping, Sequence
from typing import cast

from artagon_agent_gen.shims.constants import (
    HEADER_LINE_RE,
    REDACTED_PLACEHOLDER,
    SECRET_ARG_FLAG_RE,
    SECRET_KEY_PATTERNS,
    SECRET_VALUE_PATTERNS,
)
from artagon_agent_gen.shims.paths import redact_url_secrets, redact_urls_in_text

_URL_KEYS: frozenset[str] = frozenset({"url", "serverurl", "httpurl", "endpoint"})
_DIFF_SECRET_ASSIGN_RE = re.compile(
    r"((?:token|secret|password|passwd|api[_-]?key|authorization|bearer|credential)"
    r"\s*[:=]\s*)(?:\"[^\"]*\"|'[^']*'|[^\s,#]+)",
    re.IGNORECASE,
)


def is_sensitive_key(key: str) -> bool:
    """Return True if a configuration key name is secret-bearing."""
    return any(pattern.search(key) is not None for pattern in SECRET_KEY_PATTERNS)


def redact_url(url: str) -> str:
    """Redact userinfo, query values, and fragments from a URL string."""
    return redact_url_secrets(url, placeholder=REDACTED_PLACEHOLDER)


def redact_header_value(header_name: str, value: str) -> str:
    """Redact HTTP header values unconditionally for secret-safe previews."""
    _ = (header_name, value)
    return REDACTED_PLACEHOLDER


def redact_text_secrets(text: str) -> str:
    """Redact URL credentials/queries, Authorization headers, and known token patterns."""
    cleaned = redact_urls_in_text(text, placeholder=REDACTED_PLACEHOLDER)
    for pattern in SECRET_VALUE_PATTERNS:
        cleaned = pattern.sub(REDACTED_PLACEHOLDER, cleaned)
    return cleaned


def _redact_header_arg(raw_header: str) -> str:
    match = HEADER_LINE_RE.match(raw_header)
    if match is not None:
        return f"{match.group(1)}{match.group(2)}{REDACTED_PLACEHOLDER}"
    return REDACTED_PLACEHOLDER


def _redact_single_flag_equals(arg: str) -> str | None:
    if "=" not in arg:
        return None
    flag, raw_val = arg.split("=", 1)
    if SECRET_ARG_FLAG_RE.match(flag) is None:
        return None
    if flag.lower() in ("--header", "-h"):
        return f"{flag}={_redact_header_arg(raw_val)}"
    return f"{flag}={REDACTED_PLACEHOLDER}"


def redact_args(args: Sequence[str]) -> tuple[str, ...]:
    """Redact secret-bearing flags (--token, --api-key, -H, etc.), headers, and URLs in args."""
    out: list[str] = []
    redact_next: str | None = None
    for arg in args:
        if redact_next is not None:
            replacement = (
                _redact_header_arg(arg)
                if redact_next.lower() in ("--header", "-h")
                else REDACTED_PLACEHOLDER
            )
            out.append(replacement)
            redact_next = None
            continue
        eq_redacted = _redact_single_flag_equals(arg)
        if eq_redacted is not None:
            out.append(eq_redacted)
            continue
        if SECRET_ARG_FLAG_RE.match(arg) is not None:
            out.append(arg)
            redact_next = arg
            continue
        header_match = HEADER_LINE_RE.match(arg)
        if header_match is not None and is_sensitive_key(header_match.group(1)):
            out.append(f"{header_match.group(1)}{header_match.group(2)}{REDACTED_PLACEHOLDER}")
            continue
        out.append(redact_text_secrets(arg))
    return tuple(out)


def _redact_all_values(value: object) -> object:
    if isinstance(value, Mapping):
        mapping = cast("Mapping[object, object]", value)
        return {str(k): _redact_all_values(v) for k, v in mapping.items()}
    if isinstance(value, (list, tuple)):
        seq = cast("Sequence[object]", value)
        return [_redact_header_entry_or_value(item) for item in seq]
    return REDACTED_PLACEHOLDER


def _redact_header_entry_or_value(item: object) -> object:
    if isinstance(item, Mapping):
        entry = cast("Mapping[object, object]", item)
        if sorted(str(k) for k in entry) == ["name", "value"]:
            return {"name": entry["name"], "value": REDACTED_PLACEHOLDER}
        return _redact_all_values(entry)
    return _redact_all_values(item)


def _redact_mapping_field(key: str, raw_val: object) -> object:
    if is_sensitive_key(key):
        return _redact_all_values(raw_val)
    if key == "args" and isinstance(raw_val, (list, tuple)):
        items = cast("Sequence[object]", raw_val)
        if all(isinstance(elem, str) for elem in items):
            return list(redact_args(cast("Sequence[str]", items)))
        return redact_mcp_payload(items)
    if key.lower() in _URL_KEYS and isinstance(raw_val, str):
        return redact_url(raw_val)
    return redact_mcp_payload(raw_val)


def redact_mcp_payload(value: object) -> object:
    """Recursively redact secret slots (env, headers, args, URLs, tokens) in MCP payloads."""
    if isinstance(value, Mapping):
        mapping = cast("Mapping[object, object]", value)
        if mapping.get("kind") == "literal_secret":
            return {"kind": "literal_secret", "value": REDACTED_PLACEHOLDER}
        return {str(k): _redact_mapping_field(str(k), v) for k, v in mapping.items()}
    if isinstance(value, (list, tuple)):
        seq = cast("Sequence[object]", value)
        return [redact_mcp_payload(item) for item in seq]
    if isinstance(value, str):
        return redact_text_secrets(value)
    return value


def redact_text_for_diff(text: str) -> str:
    """Redact inline URLs, auth headers, CLI secret flags, and key=secret assignments."""
    lines: list[str] = []
    for line in text.splitlines():
        cleaned = redact_text_secrets(line)
        cleaned = _DIFF_SECRET_ASSIGN_RE.sub(rf"\1{REDACTED_PLACEHOLDER}", cleaned)
        header_match = HEADER_LINE_RE.match(cleaned.strip())
        if header_match is not None and is_sensitive_key(header_match.group(1)):
            cleaned = f"{header_match.group(1)}{header_match.group(2)}{REDACTED_PLACEHOLDER}"
        lines.append(cleaned)
    suffix = "\n" if text.endswith("\n") else ""
    return "\n".join(lines) + suffix


def unified_redacted_diff(
    existing_text: str,
    expected_text: str,
    *,
    fromfile: str = "existing",
    tofile: str = "expected",
    is_secret_bearing: bool = True,
) -> str:
    """Return a unified diff, redacting secret-bearing lines before diffing."""
    left = redact_text_for_diff(existing_text) if is_secret_bearing else existing_text
    right = redact_text_for_diff(expected_text) if is_secret_bearing else expected_text
    diff_lines = difflib.unified_diff(
        left.splitlines(keepends=True),
        right.splitlines(keepends=True),
        fromfile=fromfile,
        tofile=tofile,
    )
    return "".join(diff_lines)


def unified_redacted_payload_diff(
    existing_payload: Mapping[str, object],
    expected_payload: Mapping[str, object],
    *,
    fromfile: str = "existing",
    tofile: str = "expected",
) -> str:
    """Redact structured MCP payloads first, then return a deterministic unified diff."""
    left = json.dumps(redact_mcp_payload(existing_payload), indent=2, sort_keys=True) + "\n"
    right = json.dumps(redact_mcp_payload(expected_payload), indent=2, sort_keys=True) + "\n"
    diff_lines = difflib.unified_diff(
        left.splitlines(keepends=True),
        right.splitlines(keepends=True),
        fromfile=fromfile,
        tofile=tofile,
    )
    return "".join(diff_lines)


__all__ = [
    "REDACTED_PLACEHOLDER",
    "is_sensitive_key",
    "redact_args",
    "redact_header_value",
    "redact_mcp_payload",
    "redact_text_for_diff",
    "redact_text_secrets",
    "redact_url",
    "unified_redacted_diff",
    "unified_redacted_payload_diff",
]
