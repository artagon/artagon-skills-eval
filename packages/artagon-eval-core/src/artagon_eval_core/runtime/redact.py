"""Control-plane SecretVault implementing SecretScrubberPort and minting RedactedStr."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable, Iterator, Mapping
from functools import lru_cache, wraps
from typing import Final

from detect_secrets.core.plugins.initialize import from_plugin_classname
from detect_secrets.core.scan import scan_line
from detect_secrets.plugins.base import BasePlugin
from detect_secrets.settings import transient_settings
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
    REDACTED_PII_PLACEHOLDER,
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


def _prefilter_candidates(text: str) -> tuple[str, ...]:
    hits = {
        match
        for plugin in _detect_secrets_plugins()
        for match in plugin.analyze_string(text)
        if len(match) >= 12 and match not in ALL_REDACTION_PLACEHOLDERS
    }
    return tuple(hits)


def _lines_with_candidates(text: str, candidates: tuple[str, ...]) -> tuple[str, ...]:
    needles = tuple(
        part
        for candidate in candidates
        for part in (candidate.splitlines()[:1] or [candidate])
        if part
    )
    return tuple(
        line
        for line in text.splitlines()
        if len(line) >= 12 and any(needle in line for needle in needles)
    )


def _extract_scan_hits(line: str) -> Iterator[str]:
    for candidate in scan_line(line):
        secret_val = candidate.secret_value
        if (
            isinstance(secret_val, str)
            and len(secret_val) >= 12
            and secret_val not in ALL_REDACTION_PLACEHOLDERS
        ):
            yield secret_val


def _serialize_scans(
    scan: Callable[[tuple[str, ...]], list[str]],
) -> Callable[[tuple[str, ...]], list[str]]:
    lock = threading.Lock()

    @wraps(scan)
    def locked(lines: tuple[str, ...]) -> list[str]:
        with lock:
            return scan(lines)

    return locked


@_serialize_scans
def _detect_secrets_in_lines(lines: tuple[str, ...]) -> list[str]:
    if not lines:
        return []
    config: dict[str, object] = {
        "plugins_used": [{"name": plugin_name} for plugin_name in _DETECT_SECRETS_PLUGINS]
    }
    found: set[str] = set()
    with transient_settings(config):
        for line in lines:
            found.update(_extract_scan_hits(line))
    return sorted(found, key=len, reverse=True)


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
        out = super().scrub_text(text)
        if not out or len(out) < 12 or not self._enable_detect_secrets:
            return out
        candidates = _prefilter_candidates(out)
        if not candidates:
            return out
        for candidate in _detect_secrets_in_lines(_lines_with_candidates(out, candidates)):
            out = self._replace_outside_placeholders(out, candidate)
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
        if placeholder == REDACTED_PII_PLACEHOLDER and type(value) in (int, float):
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
