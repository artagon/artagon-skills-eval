"""Lossless external SKILL.md ingestion model and frontmatter key tables."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from pydantic import AliasChoices, Field, StrictStr

from artagon_agent_gen.domain.base import FrozenBase
from artagon_agent_gen.domain.collections import (
    JsonValue,
    PersistentMap,
    pmap_empty,
    pmap_from,
)

CORE_SPEC_KEYS: Final[frozenset[str]] = frozenset(
    {
        "name",
        "description",
        "license",
        "compatibility",
        "metadata",
        "allowed-tools",
    }
)

CLAUDE_EXTENSION_KEYS: Final[frozenset[str]] = frozenset(
    {
        "when_to_use",
        "argument-hint",
        "arguments",
        "disable-model-invocation",
        "user-invocable",
        "disallowed-tools",
        "model",
        "effort",
        "context",
        "agent",
        "background",
        "hooks",
        "paths",
        "shell",
    }
)

COPILOT_EXTENSION_KEYS: Final[frozenset[str]] = frozenset(
    {
        "argument-hint",
        "allowed-tools",
        "user-invocable",
        "disable-model-invocation",
    }
)

KIMI_EXTENSION_KEYS: Final[frozenset[str]] = frozenset(
    {
        "type",
        "whenToUse",
        "disableModelInvocation",
        "arguments",
    }
)

KNOWN_EXTENSION_KEYS: Final[frozenset[str]] = (
    CLAUDE_EXTENSION_KEYS | COPILOT_EXTENSION_KEYS | KIMI_EXTENSION_KEYS
)


def _empty_json_map() -> PersistentMap[StrictStr, JsonValue]:
    return pmap_empty()


def _extract_optional_str(
    raw: Mapping[str, JsonValue],
    key: str,
    type_errors: list[str],
) -> str | None:
    if key not in raw or raw[key] is None:
        return None
    val = raw[key]
    if isinstance(val, str):
        return val
    type_errors.append(key)
    return None


def _extract_metadata_field(
    raw: Mapping[str, JsonValue],
    type_errors: list[str],
) -> PersistentMap[StrictStr, JsonValue] | None:
    if "metadata" not in raw or raw["metadata"] is None:
        return None
    val = raw["metadata"]
    if isinstance(val, Mapping):
        return pmap_from({str(k): v for k, v in val.items()})
    type_errors.append("metadata")
    return None


def _extract_allowed_tools_field(
    raw: Mapping[str, JsonValue],
    type_errors: list[str],
) -> str | tuple[str, ...] | None:
    if "allowed-tools" not in raw or raw["allowed-tools"] is None:
        return None
    val = raw["allowed-tools"]
    if isinstance(val, str):
        return val
    if isinstance(val, tuple) and all(isinstance(item, str) for item in val):
        return tuple(str(item) for item in val)
    type_errors.append("allowed-tools")
    return None


class ParsedSkillFrontmatter(FrozenBase):
    """Lossless external SKILL.md ingestion model separating 6 core keys from extensions."""

    name: StrictStr | None = None
    description: StrictStr | None = None
    license: StrictStr | None = None
    compatibility: StrictStr | None = None
    metadata: PersistentMap[StrictStr, JsonValue] | None = None
    allowed_tools: StrictStr | tuple[StrictStr, ...] | None = Field(
        default=None,
        validation_alias=AliasChoices("allowed-tools", "allowed_tools"),
        serialization_alias="allowed-tools",
    )
    extensions: PersistentMap[StrictStr, JsonValue] = Field(default_factory=_empty_json_map)
    type_errors: tuple[StrictStr, ...] = ()

    @classmethod
    def from_mapping(cls, raw: Mapping[str, JsonValue]) -> ParsedSkillFrontmatter:
        """Ingest an untrusted frontmatter mapping without crashing on unknown keys."""
        type_errors: list[str] = []
        extensions: dict[str, JsonValue] = {
            k: v for k, v in sorted(raw.items()) if k not in CORE_SPEC_KEYS
        }
        return cls(
            name=_extract_optional_str(raw, "name", type_errors),
            description=_extract_optional_str(raw, "description", type_errors),
            license=_extract_optional_str(raw, "license", type_errors),
            compatibility=_extract_optional_str(raw, "compatibility", type_errors),
            metadata=_extract_metadata_field(raw, type_errors),
            allowed_tools=_extract_allowed_tools_field(raw, type_errors),
            extensions=pmap_from(extensions),
            type_errors=tuple(type_errors),
        )


__all__ = [
    "CLAUDE_EXTENSION_KEYS",
    "COPILOT_EXTENSION_KEYS",
    "CORE_SPEC_KEYS",
    "KIMI_EXTENSION_KEYS",
    "KNOWN_EXTENSION_KEYS",
    "ParsedSkillFrontmatter",
]
