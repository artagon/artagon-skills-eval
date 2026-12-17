"""Capability-sealed RedactedStr, immutable SecretVault, and a structlog-free redaction processor.

``RedactedStr`` values can only be minted by ``SecretVault.scrub`` or ``static_redacted_literal``,
so a model field typed ``RedactedStr`` proves its text passed redaction. Pattern scrubbing reuses
``domain.security.redaction`` (no duplicated regexes); exact registered secrets are replaced
longest-first in one alternation pass, re-checked to a bounded fixpoint, and fail closed.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, MutableMapping, Sequence
from typing import Final, LiteralString, cast, final

from pydantic import GetCoreSchemaHandler
from pydantic_core import core_schema

from artagon_agent_gen.domain.collections import JsonValue, pmap_from
from artagon_agent_gen.domain.security.redaction import (
    REDACTED_PLACEHOLDER,
    is_sensitive_key,
    redact_text_secrets,
)

_REDACTION_MINT_CAP: Final[object] = object()
MIN_SECRET_LENGTH: Final[int] = 4
_MAX_SCRUB_PASSES: Final[int] = 8

type EventDict = MutableMapping[str, object]
type RedactionProcessor = Callable[[object, str, EventDict], EventDict]


def _serialize_redacted(value: RedactedStr) -> str:
    return str(value)


@final
class RedactedStr(str):
    """A str proven to have passed redaction; raw ``str`` never validates as this type."""

    __slots__ = ()

    def __new__(cls, value: str, *, _cap: object) -> RedactedStr:
        if _cap is not _REDACTION_MINT_CAP:
            raise TypeError(
                "RedactedStr is capability-sealed; mint via SecretVault.scrub() "
                "or static_redacted_literal()"
            )
        return super().__new__(cls, value)

    def __copy__(self) -> RedactedStr:
        return self

    def __deepcopy__(self, memo: dict[int, object]) -> RedactedStr:
        _ = memo
        return self

    @classmethod
    def __get_pydantic_core_schema__(
        cls,
        source_type: object,
        handler: GetCoreSchemaHandler,
    ) -> core_schema.CoreSchema:
        _ = (source_type, handler)
        return core_schema.is_instance_schema(
            cls,
            serialization=core_schema.plain_serializer_function_ser_schema(
                _serialize_redacted,
                return_schema=core_schema.str_schema(),
            ),
        )


def _mint(text: str) -> RedactedStr:
    return RedactedStr(text, _cap=_REDACTION_MINT_CAP)


_REDACTED: Final[RedactedStr] = _mint(REDACTED_PLACEHOLDER)


def static_redacted_literal(value: LiteralString) -> RedactedStr:
    """Mint a RedactedStr from a compile-time constant message (no runtime data)."""
    return _mint(value)


def _is_usable_secret(secret: str) -> bool:
    """Ignore short values and values that are public substrings of the placeholder."""
    return len(secret) >= MIN_SECRET_LENGTH and secret not in REDACTED_PLACEHOLDER


def _secret_sort_key(secret: str) -> tuple[int, str]:
    return (-len(secret), secret)


@final
class SecretVault:
    """Immutable registry of exact secret values plus shared pattern-based scrubbing."""

    __slots__ = ("_pattern", "_secrets")
    _secrets: tuple[str, ...]
    _pattern: re.Pattern[str] | None

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        kept = tuple(sorted({s for s in secrets if _is_usable_secret(s)}, key=_secret_sort_key))
        pattern = re.compile("|".join(re.escape(s) for s in kept)) if kept else None
        object.__setattr__(self, "_secrets", kept)
        object.__setattr__(self, "_pattern", pattern)

    def __setattr__(self, name: str, value: object) -> None:
        _ = value
        raise AttributeError(f"SecretVault is immutable; cannot set {name!r}")

    def __repr__(self) -> str:
        return f"SecretVault(<{len(self._secrets)} secret(s)>)"

    @property
    def secret_count(self) -> int:
        """Number of registered exact secrets (values are never exposed)."""
        return len(self._secrets)

    def register(self, secret: str) -> SecretVault:
        """Return a new vault that also scrubs ``secret`` (ignored when shorter than 4 chars)."""
        return SecretVault((*self._secrets, secret))

    def _leaks(self, text: str) -> bool:
        return self._pattern is not None and self._pattern.search(text) is not None

    def _scrub_once(self, text: str) -> str:
        replaced = text if self._pattern is None else self._pattern.sub(REDACTED_PLACEHOLDER, text)
        return redact_text_secrets(replaced)

    def scrub(self, text: str) -> RedactedStr:
        """Replace registered secrets and known token patterns; fail closed on non-convergence."""
        current = text
        for _ in range(_MAX_SCRUB_PASSES):
            current = self._scrub_once(current)
            if not self._leaks(current):
                return _mint(current)
        return _REDACTED

    def _scrub_json_field(self, key: str, value: JsonValue) -> JsonValue:
        return _REDACTED if is_sensitive_key(key) else self.scrub_json(value)

    def scrub_json(self, value: JsonValue) -> JsonValue:
        """Recursively scrub strings, map keys, tuples, and maps (sensitive keys fully masked)."""
        if isinstance(value, str):
            return self.scrub(value)
        if isinstance(value, tuple):
            return tuple(self.scrub_json(item) for item in value)
        if isinstance(value, Mapping):
            scrubbed: dict[str, JsonValue] = {
                self.scrub(k): self._scrub_json_field(k, v) for k, v in value.items()
            }
            return pmap_from(scrubbed)
        return value


def _scrub_field(vault: SecretVault, key: str, value: object) -> object:
    return _REDACTED if is_sensitive_key(key) else _scrub_object(vault, value)


def _scrub_container(vault: SecretVault, value: object) -> object | None:
    if isinstance(value, Mapping):
        mapping = cast("Mapping[object, object]", value)
        return {vault.scrub(str(k)): _scrub_field(vault, str(k), v) for k, v in mapping.items()}
    if isinstance(value, (list, tuple)):
        items = [_scrub_object(vault, item) for item in cast("Sequence[object]", value)]
        return tuple(items) if isinstance(value, tuple) else items
    return None


def _scrub_object(vault: SecretVault, value: object) -> object:
    if isinstance(value, str):
        return vault.scrub(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    container = _scrub_container(vault, value)
    return vault.scrub(str(value)) if container is None else container


def make_redaction_processor(vault: SecretVault) -> RedactionProcessor:
    """Return a structlog-compatible processor that scrubs every key and nested value."""

    def _redaction_processor(logger: object, method_name: str, event_dict: EventDict) -> EventDict:
        _ = (logger, method_name)
        scrubbed: dict[str, object] = {
            vault.scrub(key): _scrub_field(vault, key, value) for key, value in event_dict.items()
        }
        return scrubbed

    return _redaction_processor


__all__ = [
    "MIN_SECRET_LENGTH",
    "EventDict",
    "RedactedStr",
    "RedactionProcessor",
    "SecretVault",
    "make_redaction_processor",
    "static_redacted_literal",
]
