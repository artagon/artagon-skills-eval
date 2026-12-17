"""Pure POSIX path hygiene, canonical caseless collision keys, and URL validation helpers."""

from __future__ import annotations

import ipaddress
import re
import unicodedata
from urllib.parse import SplitResult, urlsplit, urlunsplit

from artagon_agent_gen.shims.constants import (
    MACHINE_LOCAL_PATH_RE,
    PATH_TEMPLATE_ENV_SEG_RE,
    REDACTED_PLACEHOLDER,
    URI_SCHEME_RE,
    WINDOWS_DRIVE_RE,
)

_INLINE_URL_RE = re.compile(r"https?://[^\s\"'<>`]+")


def _check_single_char(ch: str, *, allow_lf_tab: bool) -> None:
    code = ord(ch)
    if 0xD800 <= code <= 0xDFFF:
        raise ValueError("UTF-16 surrogate codepoints are forbidden")
    if code == 0x7F or (code < 0x20 and not (allow_lf_tab and ch in ("\n", "\t"))):
        raise ValueError("Control characters are forbidden")


def check_no_control_or_surrogate(value: str, *, allow_lf_tab: bool = True) -> None:
    """Reject CR/CRLF, UTF-16 surrogates, and control characters using static errors."""
    if "\r" in value:
        raise ValueError("CR/CRLF line endings are forbidden")
    for ch in value:
        _check_single_char(ch, allow_lf_tab=allow_lf_tab)


def check_no_machine_local_paths(value: str) -> None:
    """Reject machine-local filesystem prefixes using static error messages."""
    if MACHINE_LOCAL_PATH_RE.search(value) is not None:
        raise ValueError("Machine-local filesystem prefixes are forbidden")


def _validate_rel_prefix(value: str) -> None:
    if not value:
        raise ValueError("Relative path must not be empty")
    if value.startswith(("/", "\\", "~")) or "\\" in value:
        raise ValueError("Path must be a clean relative POSIX path")
    if URI_SCHEME_RE.match(value) is not None or value.lower().startswith("file:"):
        raise ValueError("URI schemes are forbidden in relative paths")
    if WINDOWS_DRIVE_RE.match(value) is not None:
        raise ValueError("Windows drive prefixes are forbidden in relative paths")


def validate_safe_rel_path(value: str) -> str:
    """Validate a safe relative POSIX path with static error messages."""
    check_no_control_or_surrogate(value, allow_lf_tab=False)
    check_no_machine_local_paths(value)
    _validate_rel_prefix(value)
    segments = value.split("/")
    if any(seg in ("", ".", "..") for seg in segments):
        raise ValueError("Path contains forbidden traversal or empty segment")
    if any(WINDOWS_DRIVE_RE.match(seg) is not None for seg in segments):
        raise ValueError("Windows drive prefixes are forbidden in relative paths")
    return value


def _validate_template_segments(segments: list[str]) -> None:
    first = segments[0]
    has_prefix = first == "~" or PATH_TEMPLATE_ENV_SEG_RE.match(first) is not None
    rest = segments[1:] if has_prefix else segments
    if not rest or any(seg in ("", ".", "..") for seg in rest):
        raise ValueError("Path template contains forbidden traversal or empty segment")


def validate_path_template(value: str) -> str:
    """Validate a portable path template allowing leading ~ or ${ENV_VAR} segment."""
    check_no_control_or_surrogate(value, allow_lf_tab=False)
    check_no_machine_local_paths(value)
    if not value or "\\" in value:
        raise ValueError("Path template must use clean POSIX separators")
    if URI_SCHEME_RE.match(value) is not None or WINDOWS_DRIVE_RE.match(value) is not None:
        raise ValueError("URI schemes and Windows drives are forbidden in path templates")
    _validate_template_segments(value.split("/"))
    return value


def collision_key(dev: int, ino: int, rel_path: str) -> tuple[int, int, str]:
    """Return canonical caseless case-folded collision key for a pinned root and relative path."""
    normalized = unicodedata.normalize("NFD", unicodedata.normalize("NFD", rel_path).casefold())
    return (dev, ino, normalized)


def is_loopback_host(host: str) -> bool:
    """Return True when host is localhost or a loopback IPv4/IPv6 address."""
    lower = host.strip().lower().strip("[]")
    if not lower:
        return False
    if lower == "localhost":
        return True
    try:
        return ipaddress.ip_address(lower).is_loopback
    except ValueError:
        return False


def _validate_url_port(url_parts: SplitResult) -> None:
    try:
        _ = url_parts.port
    except ValueError as exc:
        raise ValueError("URL contains an invalid port") from exc


def _validate_parsed_url(parsed: SplitResult) -> None:
    _validate_url_port(parsed)
    if not parsed.hostname:
        raise ValueError("URL must include a hostname")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("URL must not embed credentials or userinfo")
    if parsed.fragment:
        raise ValueError("URL must not contain a fragment")
    is_allowed_http = parsed.scheme == "http" and is_loopback_host(parsed.hostname)
    if parsed.scheme != "https" and not is_allowed_http:
        raise ValueError("URL must use https or loopback http scheme")


def validate_loopback_or_https_url(value: str) -> str:
    """Validate an HTTPS URL or loopback HTTP URL using pure urllib.parse.urlsplit."""
    check_no_control_or_surrogate(value, allow_lf_tab=False)
    check_no_machine_local_paths(value)
    if any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in value):
        raise ValueError("URL must not contain whitespace or control characters")
    _validate_parsed_url(urlsplit(value))
    return value


def _redact_query_string(query: str, placeholder: str) -> str:
    if not query:
        return ""
    redacted_parts: list[str] = []
    for part in query.split("&"):
        if "=" in part:
            key, _ = part.split("=", 1)
            redacted_parts.append(f"{key}={placeholder}")
        elif part:
            redacted_parts.append(placeholder)
    return "&".join(redacted_parts)


def redact_url_secrets(url: str, *, placeholder: str = REDACTED_PLACEHOLDER) -> str:
    """Redact userinfo, query parameter values, and fragments from a URL string."""
    parsed = urlsplit(url)
    if not parsed.scheme or not parsed.netloc:
        return url
    netloc = parsed.netloc
    if "@" in netloc:
        _, host_part = netloc.rsplit("@", 1)
        netloc = f"{placeholder}@{host_part}"
    query = _redact_query_string(parsed.query, placeholder)
    fragment = placeholder if parsed.fragment else ""
    return urlunsplit((parsed.scheme, netloc, parsed.path, query, fragment))


def redact_urls_in_text(text: str, *, placeholder: str = REDACTED_PLACEHOLDER) -> str:
    """Redact userinfo, query values, and fragments on all HTTP(S) URLs embedded in text."""
    return _INLINE_URL_RE.sub(
        lambda match: redact_url_secrets(match.group(0), placeholder=placeholder),
        text,
    )


__all__ = [
    "check_no_control_or_surrogate",
    "check_no_machine_local_paths",
    "collision_key",
    "is_loopback_host",
    "redact_url_secrets",
    "redact_urls_in_text",
    "validate_loopback_or_https_url",
    "validate_path_template",
    "validate_safe_rel_path",
]
