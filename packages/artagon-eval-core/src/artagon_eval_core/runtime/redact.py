"""Control-plane SecretVault implementing SecretScrubberPort and minting RedactedStr."""

from __future__ import annotations

import re
import threading
from collections.abc import Iterable, Mapping
from functools import lru_cache
from typing import Final

from detect_secrets.core.plugins.initialize import from_plugin_classname
from detect_secrets.plugins.base import BasePlugin
from rpds import HashTrieMap

from artagon_eval_core.domain.primitives import (
    NonNegInt,
    PositiveInt,
    RedactedJsonValue,
    RedactedStr,
    mint_redacted_str,
)
from artagon_eval_core.domain.types import JsonValue
from artagon_eval_core.shims.scrub import (
    ALL_REDACTION_PLACEHOLDERS,
    REDACTED_PLACEHOLDER,
    StdlibSecretScrubber,
    field_placeholder,
)

_DETECT_SECRETS_PLUGINS: Final[tuple[str, ...]] = (
    "AWSKeyDetector",
    "AzureStorageKeyDetector",
    "BasicAuthDetector",
    "DiscordBotTokenDetector",
    "GitHubTokenDetector",
    "GitLabTokenDetector",
    "JwtTokenDetector",
    "NpmDetector",
    "OpenAIDetector",
    "PrivateKeyDetector",
    "SendGridDetector",
    "SlackDetector",
    "StripeDetector",
    "TelegramBotTokenDetector",
    "TwilioKeyDetector",
)


_PLUGIN_INIT_LOCK: Final = threading.Lock()


@lru_cache(maxsize=1)
def _load_detect_secrets_plugins() -> tuple[BasePlugin, ...]:
    return tuple(from_plugin_classname(name) for name in _DETECT_SECRETS_PLUGINS)


def _detect_secrets_plugins() -> tuple[BasePlugin, ...]:
    with _PLUGIN_INIT_LOCK:
        return _load_detect_secrets_plugins()


def _detect_secret_hits(text: str) -> tuple[str, ...]:
    """Return detect-secrets regex hits, longest first, so no hit is split by a shorter one.

    The plugins' `analyze_string` is the same regex pass `scan_line` wraps; reusing its hits
    directly avoids a second per-line scan and the global `transient_settings` lock. Dropping
    detect-secrets' heuristic false-positive filters only widens redaction (fail-closed).
    """
    hits = {
        match
        for plugin in _detect_secrets_plugins()
        for match in plugin.analyze_string(text)
        if len(match) >= 12 and match not in ALL_REDACTION_PLACEHOLDERS
    }
    return tuple(sorted(hits, key=lambda hit: (-len(hit), hit)))


_PEM_BEGIN: Final[str] = r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----"
_PEM_END: Final[str] = r"-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----"
# Real or JSON-escaped line breaks.
_PEM_SEP: Final[str] = r"(?:\r?\n|\\r\\n|\\n)"
_PEM_EOL: Final[str] = r"(?=\r?\n|\\r\\n|\\n|$)"
# One unterminated-body line: empty, pure base64, or an RFC 1421 encapsulated header.
_PEM_LINE: Final[str] = (
    rf"[ \t]*(?:[A-Za-z0-9+/=]+|(?:Proc-Type|DEK-Info):[^\r\n\\]*)?[ \t]*{_PEM_EOL}"
)
_PEM_PRIVATE_KEY_RE: Final[re.Pattern[str]] = re.compile(
    rf"{_PEM_BEGIN}(?:.*?{_PEM_END}"
    rf"|(?:[ \t]+[A-Za-z0-9+/=]{{16,}}{_PEM_EOL})?(?:{_PEM_SEP}{_PEM_LINE}){{0,256}})",
    re.DOTALL,
)


def _decode_stream_text(raw: str | bytes | None) -> str:
    if raw is None:
        return ""
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="replace")
    return raw


class SecretVault(StdlibSecretScrubber):
    """Control-plane redactor combining StdlibSecretScrubber and detect-secrets."""

    def __init__(
        self,
        exact_secrets: Iterable[str] = (),
        *,
        min_exact_len: int = 6,
        enable_detect_secrets: bool = True,
    ) -> None:
        super().__init__(exact_secrets, min_exact_len=min_exact_len)
        self._enable_detect_secrets = enable_detect_secrets

    @property
    def redacted_count(self) -> NonNegInt:
        return super().redacted_count

    def register_exact_secrets(self, secrets: tuple[str, ...]) -> None:
        for secret in secrets:
            self.register_secret(secret)

    def scrub_text(self, text: str) -> str:
        out = super().scrub_text(self._scrub_pem_private_keys(text))
        if not out or len(out) < 12 or not self._enable_detect_secrets:
            return out
        for candidate in _detect_secret_hits(out):
            out = self._replace_outside_placeholders(out, candidate)
        return out

    def _scrub_pem_private_keys(self, text: str) -> str:
        """Replace whole PEM private-key blocks (header, base64 body, footer) before other passes."""
        if "PRIVATE KEY" not in text:
            return text
        out, hits = _PEM_PRIVATE_KEY_RE.subn(REDACTED_PLACEHOLDER, text)
        self._bump_count(hits)
        return out

    def scrub(self, raw: str) -> RedactedStr:
        """Scrub raw text and mint a sealed RedactedStr."""
        return mint_redacted_str(self.scrub_text(raw))

    def scrub_json(self, raw: JsonValue) -> RedactedJsonValue:
        """Recursively scrub a closed immutable JsonValue into a RedactedJsonValue."""
        if raw is None or isinstance(raw, (bool, int, float)):
            return raw
        if isinstance(raw, str):
            return self.scrub(raw)
        if isinstance(raw, tuple):
            return tuple(self.scrub_json(item) for item in raw)
        return self._scrub_persistent_map(raw)

    def _scrub_persistent_map(
        self,
        mapping: Mapping[str, JsonValue],
        forced: str | None = None,
    ) -> HashTrieMap[str, RedactedJsonValue]:
        items: dict[str, RedactedJsonValue] = {}
        for key, clean_key in self.scrubbed_keys(mapping):
            placeholder = forced or field_placeholder(key)
            value = mapping[key]
            items[clean_key] = (
                self._scrub_forced(value, placeholder) if placeholder else self.scrub_json(value)
            )
        return HashTrieMap(items)

    def _scrub_forced(self, value: JsonValue, placeholder: str) -> RedactedJsonValue:
        if isinstance(value, str):
            return mint_redacted_str(self.force_string(value, placeholder))
        if isinstance(value, tuple):
            return tuple(self._scrub_forced(item, placeholder) for item in value)
        if isinstance(value, Mapping):
            return self._scrub_persistent_map(value, placeholder)
        if isinstance(value, (bool, int, float)):
            # Every non-null scalar under a forced secret or PII key is redacted.
            self._bump_count(1)
            return mint_redacted_str(placeholder)
        return value

    def _scrub_sensitive_json(self, value: JsonValue) -> RedactedJsonValue:
        return self._scrub_forced(value, REDACTED_PLACEHOLDER)

    def scrub_excerpt(
        self,
        *,
        stdout_text: str | bytes | None = None,
        stderr_text: str | bytes | None = None,
        max_chars: PositiveInt = 400,
    ) -> RedactedStr:
        """Produce a bounded, redacted diagnostic excerpt prioritizing stderr then stdout."""
        stderr_clean = _decode_stream_text(stderr_text).strip()
        stdout_clean = _decode_stream_text(stdout_text).strip()
        combined = stderr_clean if stderr_clean else stdout_clean
        if stderr_clean and stdout_clean:
            combined = f"stderr={stderr_clean} | stdout={stdout_clean}"
        scrubbed = self.scrub_text(combined)
        if len(scrubbed) > max_chars:
            scrubbed = scrubbed[: max_chars - 3] + "..." if max_chars >= 3 else scrubbed[:max_chars]
        return mint_redacted_str(scrubbed)
