"""Pure-stdlib exact-token and regex secret scrubber for ADR-0012 hot-path shims."""

from __future__ import annotations

import re
from functools import lru_cache

TYPE_CHECKING = False  # ADR-0012: keep `typing` off the cold-import path
if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Iterator, Mapping
    from typing import Final

REDACTED_PLACEHOLDER: Final[str] = "[REDACTED_SECRET]"

REDACTED_PII_PLACEHOLDER: Final[str] = "[REDACTED_PII]"
ALL_REDACTION_PLACEHOLDERS: Final = frozenset((REDACTED_PLACEHOLDER, REDACTED_PII_PLACEHOLDER))

_PII_EXACT_KEYS_LOWER: frozenset[str] = frozenset(
    {
        "user.email",
        "user.account_id",
        "user.account_uuid",
        "user.id",
        "user.name",
        "user.full_name",
        "user.hash",
        "user.roles",
        "user.scope",
        "enduser.id",
        "enduser.email",
        "enduser.name",
        "enduser.role",
        "enduser.scope",
        "organization.id",
        "organization.name",
        "organization.uuid",
        "org.id",
        "org.uuid",
        "account.id",
        "account.uuid",
        "account.email",
        "account.name",
        "customer.id",
        "customer.email",
        "tenant.id",
        "github.user",
        "github.login",
        "github.email",
        "copilot.user",
        "anthropic.user_id",
        "openai.organization",
        "openai.org_id",
        "user_email",
        "useremail",
        "email",
        "email_address",
        "emailaddress",
        "operator_email",
        "account_email",
        "account_id",
        "accountid",
        "account_uuid",
        "accountuuid",
        "user_account_id",
        "useraccountid",
        "user_account_uuid",
        "useraccountuuid",
        "user_id",
        "userid",
        "enduser_id",
        "enduserid",
        "user_name",
        "username",
        "full_name",
        "fullname",
        "organization_id",
        "organizationid",
        "organization_uuid",
        "organizationuuid",
        "org_id",
        "orgid",
        "org_uuid",
        "orguuid",
        "customer_id",
        "customerid",
        "customer_email",
        "customeremail",
        "tenant_id",
        "tenantid",
    }
)
_PII_DOTTED_PREFIXES: tuple[str, ...] = ("enduser.", "account.", "customer.")


@lru_cache(maxsize=1)
def _email_pii_re() -> re.Pattern[str]:
    return re.compile(
        r"(?<![\\A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b(?![:(]|\.[A-Za-z0-9-])"
    )


def is_pii_field_name(key_str: str) -> bool:
    name = key_str.lower()
    return name in _PII_EXACT_KEYS_LOWER or name.startswith(_PII_DOTTED_PREFIXES)


def unique_scrubbed_key(existing: Collection[str], scrubbed_key: str, raw_key: str) -> str:
    if raw_key == scrubbed_key or scrubbed_key not in existing:
        return scrubbed_key
    index = 2
    while f"{scrubbed_key}_{index}" in existing:
        index += 1
    return f"{scrubbed_key}_{index}"


def field_placeholder(key: str) -> str | None:
    if is_sensitive_field_name(key):
        return REDACTED_PLACEHOLDER
    return REDACTED_PII_PLACEHOLDER if is_pii_field_name(key) else None


_AUTH_HEADER_PATTERN: Final[str] = (
    r"(?i)((?:(?<![A-Za-z0-9_-])Bearer|"
    r"(?:Proxy-)?Authorization[\"']?[ \t]*[:=][ \t]*[\"']?Basic)[ \t]+)[A-Za-z0-9._~+/=-]{10,}"
)
_BASIC_B64_PATTERN: Final[str] = (
    r"(?<![A-Za-z0-9_-])(Basic[ \t]+)"
    r"(?:[A-Za-z0-9+/]{10,}={1,2}"
    r"|(?=[A-Za-z0-9+/]*[a-z])(?=[A-Za-z0-9+/]*[A-Z])(?=[A-Za-z0-9+/]*[0-9])[A-Za-z0-9+/]{12,}={0,2})"
    r"(?![A-Za-z0-9._~+/=-])"
)
_AUTH_PATTERN_NAMES: Final[frozenset[str]] = frozenset({"auth_header", "basic_auth_b64"})
# Scoped flags only: `_compiled_patterns` joins patterns as `(?:a)|(?:b)`, where a global
# `(?s)` is a compile error. The terminated body stops at the next BEGIN/END marker (linear
# time); an unterminated header redacts only PEM body characters, never trailing log text.
_PEM_END: Final[str] = r"-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----"
_PEM_PRIVATE_KEY_PATTERN: Final[str] = (
    r"(?s:-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----"
    r"(?:[^-]*(?:-(?!----(?:BEGIN|END) )[^-]*)*" + _PEM_END + r"|[A-Za-z0-9+/=\s]{0,8192}))"
)

SECRET_PATTERNS: Final[tuple[tuple[str, str], ...]] = (
    ("pem_private_key", _PEM_PRIVATE_KEY_PATTERN),
    ("anthropic_key", r"\bsk-ant-[A-Za-z0-9_-]{10,}\b"),
    ("openai_key", r"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{16,}\b"),
    ("github_pat", r"\b(?:gh[pousr]_[A-Za-z0-9_]{12,}|github_pat_[A-Za-z0-9_]{16,})\b"),
    ("google_api_key", r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    ("jwt", r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
    ("google_oauth_access", r"\bya29\.[A-Za-z0-9._-]{12,}\b"),
    ("google_oauth_refresh", r"(?<![A-Za-z0-9])1//[0-9A-Za-z_-]{16,}\b"),
    ("auth_header", _AUTH_HEADER_PATTERN),
    ("basic_auth_b64", _BASIC_B64_PATTERN),
)

_SAFE_METADATA_KEYS: Final[frozenset[str]] = frozenset(
    {
        "secret_file_consumed",
        "secret_api_key_path",
        "secret_env_path",
        "api_key_env_name",
        "api_key_ref",
        "scrubbed_env_keys",
    }
)

_SENSITIVE_FAST_SUBSTRINGS: Final = ("key", "token", "secret", "password", "cookie", "auth")


@lru_cache(maxsize=1)
def _compiled_patterns() -> tuple[re.Pattern[str], tuple[re.Pattern[str], ...]]:
    direct_union = "|".join(
        f"(?:{pat})" for name, pat in SECRET_PATTERNS if name not in _AUTH_PATTERN_NAMES
    )
    direct_re = re.compile(direct_union)
    auth_patterns = (re.compile(_AUTH_HEADER_PATTERN), re.compile(_BASIC_B64_PATTERN))
    return direct_re, auth_patterns


@lru_cache(maxsize=1)
def _sensitive_field_re() -> re.Pattern[str]:
    return re.compile(
        r"(?i:(?:^|_|-)(?:api_?key|auth_?token|api_?token|access_?token|refresh_?token|"
        r"oauth_?token|bearer_?token|session_?token|id_?token|client_?secret|private_?key|"
        r"password|secret|cookie|authorization)(?:$|_|-))"
        r"|(?:[a-z0-9](?:ApiKey|ClientSecret|PrivateKey|Password|Secret|Cookie)$)"
        r"|(?:(?<!first)(?<!input)(?<!output)(?<!prompt)(?<!completion)(?<!total)(?<!max)[a-z0-9]Token$)"
    )


def is_sensitive_field_name(key_str: str) -> bool:
    """Return True when a field or env name denotes a secret credential value."""
    if key_str in _SAFE_METADATA_KEYS:
        return False
    low = key_str.lower()
    if not any(sub in low for sub in _SENSITIVE_FAST_SUBSTRINGS):
        return False
    return bool(_sensitive_field_re().search(key_str))


def _clean_exact_secrets(exact_secrets: Iterable[str], min_len: int) -> list[str]:
    cleaned = {s.strip() for s in exact_secrets if len(s.strip()) >= min_len}
    return sorted(cleaned, key=len, reverse=True)


class StdlibSecretScrubber:
    """Pure-stdlib pre-write redactor scrubbing exact credentials and known token regexes."""

    def __init__(self, exact_secrets: Iterable[str] = (), *, min_exact_len: int = 6) -> None:
        self._min_exact_len = min_exact_len
        self._exact_secrets: list[str] = _clean_exact_secrets(exact_secrets, min_exact_len)
        self._redacted_count: int = 0

    @property
    def redacted_count(self) -> int:
        return self._redacted_count

    @property
    def exact_secrets(self) -> tuple[str, ...]:
        return tuple(self._exact_secrets)

    def _bump_count(self, delta: int) -> None:
        self._redacted_count += delta

    def register_secret(self, secret: str, *, min_len: int | None = None) -> None:
        threshold = self._min_exact_len if min_len is None else min_len
        val = secret.strip()
        if len(val) >= threshold and val not in self._exact_secrets:
            self._exact_secrets.append(val)
            self._exact_secrets.sort(key=len, reverse=True)

    def scrub_text(self, text: str) -> str:
        if not text:
            return text
        out = self._scrub_exact(text)
        return self._scrub_patterns(out)

    def _replace_outside_placeholders(self, text: str, secret: str) -> str:
        parts = re.split(r"(\[REDACTED_SECRET\]|\[REDACTED_PII\])", text)
        hits = sum(part.count(secret) for part in parts[::2])
        if hits == 0:
            return text
        self._bump_count(hits)
        parts[::2] = [part.replace(secret, REDACTED_PLACEHOLDER) for part in parts[::2]]
        return "".join(parts)

    def _scrub_exact(self, text: str) -> str:
        out = text
        for secret in self._exact_secrets:
            if secret in ALL_REDACTION_PLACEHOLDERS or secret not in out:
                continue
            if any(marker in secret for marker in ALL_REDACTION_PLACEHOLDERS):
                self._bump_count(out.count(secret))
                out = out.replace(secret, REDACTED_PLACEHOLDER)
            else:
                out = self._replace_outside_placeholders(out, secret)
        return out

    def _scrub_patterns(self, text: str) -> str:
        out = text
        if len(out) >= 16:
            direct_re, auth_patterns = _compiled_patterns()
            out, n_direct = direct_re.subn(REDACTED_PLACEHOLDER, out)
            self._bump_count(n_direct)
            for auth_re in auth_patterns:
                out, n_auth = auth_re.subn(rf"\1{REDACTED_PLACEHOLDER}", out)
                self._bump_count(n_auth)
        if "@" in out:
            out, n_pii = _email_pii_re().subn(REDACTED_PII_PLACEHOLDER, out)
            self._bump_count(n_pii)
        return out

    def scrubbed_keys(self, keys: Iterable[str]) -> Iterator[tuple[str, str]]:
        pairs = [(key, self.scrub_text(key)) for key in sorted(keys)]
        occupied = {key for key, clean in pairs if key == clean}
        for key, clean in pairs:
            unique = unique_scrubbed_key(occupied, clean, key)
            occupied.add(unique)
            yield key, unique

    def force_string(self, value: str, placeholder: str) -> str:
        if not value or value in ALL_REDACTION_PLACEHOLDERS:
            return value
        self._bump_count(1)
        return placeholder

    def scrub_mapping_strings(self, mapping: Mapping[str, str]) -> dict[str, str]:
        """Scrub a flat string mapping, forcing full redaction on sensitive keys."""
        out: dict[str, str] = {}
        for key, clean in self.scrubbed_keys(mapping):
            placeholder = field_placeholder(key)
            value = mapping[key]
            out[clean] = (
                self.force_string(value, placeholder) if placeholder else self.scrub_text(value)
            )
        return out
