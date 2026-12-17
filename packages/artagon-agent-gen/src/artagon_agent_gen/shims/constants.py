"""Shared pure constants and \\Z-anchored regexes for artagon-agent-gen."""

from __future__ import annotations

import re
from typing import Final

# Stage-1 NTM persona contract parity constants (matched against scripts/lib/ntm_personas.py).
NTM_MAX_PART_BYTES: Final[int] = 4096
NTM_PROTOCOL_LINT_RE: Final[re.Pattern[str]] = re.compile(
    r"fetch_inbox|macro_start_session|register_agent|send_message|acknowledge|"
    r"Agent Mail|\bACK\b|\binbox\b|ntm-swarm-event",
    re.IGNORECASE,
)

REDACTED_PLACEHOLDER: Final[str] = "<redacted>"

# RFC 7230 hop-by-hop headers plus host/content-length/proxy-authorization.
HOP_BY_HOP_HEADERS: Final[frozenset[str]] = frozenset(
    {
        "connection",
        "content-length",
        "host",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "proxy-connection",
        "te",
        "trailer",
        "trailers",
        "transfer-encoding",
        "upgrade",
    }
)

# Draft 2020-12 / Pydantic Field(pattern=...) strings (Rust regex anchors ^/$ to whole string).
KEBAB_SLUG_SCHEMA_PATTERN: Final[str] = r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$"
MCP_SERVER_KEY_SCHEMA_PATTERN: Final[str] = r"^[a-z][a-z0-9_-]{0,63}$"
ENV_VAR_NAME_SCHEMA_PATTERN: Final[str] = r"^[A-Za-z_][A-Za-z0-9_]{0,127}$"
MCP_HEADER_NAME_SCHEMA_PATTERN: Final[str] = r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]{1,128}$"
MCP_TOOL_PATTERN_SCHEMA_PATTERN: Final[str] = r"^(\*|[A-Za-z0-9_.*:-]+)$"
SHA256_HEX_SCHEMA_PATTERN: Final[str] = r"^[0-9a-f]{64}$"

# Python stdlib regexes anchored strictly with \A...\Z (never $ to avoid trailing-LF bypass).
KEBAB_SLUG_RE: Final[re.Pattern[str]] = re.compile(r"\A[a-z][a-z0-9]*(?:-[a-z0-9]+)*\Z")
MCP_SERVER_KEY_RE: Final[re.Pattern[str]] = re.compile(r"\A[a-z][a-z0-9_-]{0,63}\Z")
ENV_VAR_NAME_RE: Final[re.Pattern[str]] = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]{0,127}\Z")
MCP_HEADER_NAME_RE: Final[re.Pattern[str]] = re.compile(r"\A[!#$%&'*+\-.^_`|~0-9A-Za-z]{1,128}\Z")
MCP_TOOL_PATTERN_RE: Final[re.Pattern[str]] = re.compile(r"\A(?:\*|[A-Za-z0-9_.*:-]+)\Z")
SHA256_HEX_RE: Final[re.Pattern[str]] = re.compile(r"\A[0-9a-f]{64}\Z")
PATH_TEMPLATE_ENV_SEG_RE: Final[re.Pattern[str]] = re.compile(
    r"\A\$\{[A-Za-z_][A-Za-z0-9_]{0,127}\}\Z"
)

MACHINE_LOCAL_PATH_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:^|[\s\"'(`=])(?:/Users/|/home/|/opt/homebrew/|file://)"
)
URI_SCHEME_RE: Final[re.Pattern[str]] = re.compile(r"\A[A-Za-z][A-Za-z0-9+.-]*://")
WINDOWS_DRIVE_RE: Final[re.Pattern[str]] = re.compile(r"\A[A-Za-z]:")

# Secret-bearing configuration key patterns for fail-closed redaction.
SECRET_KEY_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"\A(?:env|headers|http_headers)\Z", re.IGNORECASE),
    re.compile(
        r"(?:bearer|authorization|token|secret|password|passwd|api[_-]?key|"
        r"private[_-]?key|access[_-]?key|client[_-]?secret|credential)",
        re.IGNORECASE,
    ),
)

# Common credential/token value patterns detected in free text, args, or diffs.
SECRET_VALUE_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"\b(?:Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{4,}", re.IGNORECASE),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{12,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bsk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
)

# CLI argument flag names whose inline (=value) or following token is secret-bearing.
SECRET_ARG_FLAG_RE: Final[re.Pattern[str]] = re.compile(
    r"\A(?:--?(?:api[-_]?key|auth(?:orization)?|bearer|client[-_]?secret|"
    r"access[-_]?token|refresh[-_]?token|private[-_]?key|secret(?:[-_]?key)?|"
    r"token|pass(?:word|wd)?|header)|-H)\Z",
    re.IGNORECASE,
)

HEADER_LINE_RE: Final[re.Pattern[str]] = re.compile(
    r"\A([!#$%&'*+\-.^_`|~0-9A-Za-z]{1,128})(\s*:\s*)(.*)\Z"
)

__all__ = [
    "ENV_VAR_NAME_RE",
    "ENV_VAR_NAME_SCHEMA_PATTERN",
    "HEADER_LINE_RE",
    "HOP_BY_HOP_HEADERS",
    "KEBAB_SLUG_RE",
    "KEBAB_SLUG_SCHEMA_PATTERN",
    "MACHINE_LOCAL_PATH_RE",
    "MCP_HEADER_NAME_RE",
    "MCP_HEADER_NAME_SCHEMA_PATTERN",
    "MCP_SERVER_KEY_RE",
    "MCP_SERVER_KEY_SCHEMA_PATTERN",
    "MCP_TOOL_PATTERN_RE",
    "MCP_TOOL_PATTERN_SCHEMA_PATTERN",
    "NTM_MAX_PART_BYTES",
    "NTM_PROTOCOL_LINT_RE",
    "PATH_TEMPLATE_ENV_SEG_RE",
    "REDACTED_PLACEHOLDER",
    "SECRET_ARG_FLAG_RE",
    "SECRET_KEY_PATTERNS",
    "SECRET_VALUE_PATTERNS",
    "SHA256_HEX_RE",
    "SHA256_HEX_SCHEMA_PATTERN",
    "URI_SCHEME_RE",
    "WINDOWS_DRIVE_RE",
]
