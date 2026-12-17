"""Pure non-trust layered config overlay: convenience defaults only, never trust grants."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Final, Literal, cast

from pydantic import StrictBool, ValidationError, field_validator

from artagon_agent_gen.domain.base import FrozenBase
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import (
    ACTIVE_AGENT_TARGETS,
    AgentTargetId,
    McpTargetId,
    parse_harness_id,
    parse_mcp_target_id,
)

type OverlayMcpPreset = Literal["strict", "read-only", "developer", "research", "autonomous"]
_FORBIDDEN_EXACT: Final[frozenset[str]] = frozenset(
    {"force", "shared_permissions", "python_dsl", "bundled_hooks", "project_stdio_mcp"}
)
_FORBIDDEN_FRAGMENTS: Final[tuple[str, ...]] = ("trust", "allowlist", "allow_list", "dsl")
_FORBIDDEN_PREFIXES: Final[tuple[str, ...]] = ("allow_", "allowed_", "permit_")


def _is_forbidden_key(key: str) -> bool:
    norm = key.strip().lower().replace("-", "_")
    return (
        norm in _FORBIDDEN_EXACT
        or norm.startswith(_FORBIDDEN_PREFIXES)
        or any(fragment in norm for fragment in _FORBIDDEN_FRAGMENTS)
    )


def find_forbidden_overlay_keys(raw: object, prefix: str = "") -> tuple[str, ...]:
    """Return dotted paths of every trust-grant, hook-allowlist, or DSL-trust key (recursive)."""
    found: list[str] = []
    if isinstance(raw, Mapping):
        for key, value in cast("Mapping[object, object]", raw).items():
            path = f"{prefix}{key}"
            if _is_forbidden_key(str(key)):
                found.append(path)
            found.extend(find_forbidden_overlay_keys(value, f"{path}."))
    elif isinstance(raw, (list, tuple)):
        for index, item in enumerate(cast("Sequence[object]", raw)):
            found.extend(find_forbidden_overlay_keys(item, f"{prefix}{index}."))
    return tuple(sorted(found))


def _parse_agent_target(raw: object) -> AgentTargetId:
    resolved = parse_harness_id(str(raw))
    for target in ACTIVE_AGENT_TARGETS:
        if target is resolved:
            return target
    raise ValueError("Harness is not an agent compilation target")


class ConfigOverlay(FrozenBase):
    """Optional project/user defaults; every field is inert presentation or selection data."""

    output_format: Literal["text", "json"] | None = None
    agent_targets: tuple[AgentTargetId, ...] | None = None
    mcp_providers: tuple[McpTargetId, ...] | None = None
    mcp_preset: OverlayMcpPreset | None = None
    strict_projections: StrictBool | None = None

    @field_validator("agent_targets", mode="before")
    @classmethod
    def _validate_agent_targets(cls, value: object) -> object:
        if not isinstance(value, (list, tuple)):
            return value
        return tuple(_parse_agent_target(item) for item in cast("Sequence[object]", value))

    @field_validator("mcp_providers", mode="before")
    @classmethod
    def _validate_mcp_providers(cls, value: object) -> object:
        if not isinstance(value, (list, tuple)):
            return value
        return tuple(parse_mcp_target_id(str(item)) for item in cast("Sequence[object]", value))


def parse_config_overlay(raw: object) -> ConfigOverlay:
    """Validate one overlay layer, failing closed on any trust-related or unknown field."""
    forbidden = find_forbidden_overlay_keys(raw)
    if forbidden:
        raise DomainError(
            "Config overlay must not grant trust, hook allowlists, or DSL trust",
            exit_code=ExitCode.TRUST_DENIED,
            reason_code=ReasonCode.TRUST_DENIED,
            details={"forbidden_keys": forbidden},
        )
    if not isinstance(raw, Mapping):
        raise DomainError(
            "Config overlay must be a mapping",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    try:
        return ConfigOverlay.model_validate(dict(cast("Mapping[str, object]", raw)))
    except ValidationError as exc:
        raise DomainError(
            "Config overlay failed strict validation",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
            details={"error_count": exc.error_count()},
        ) from exc


def merge_config_overlays(*layers: ConfigOverlay) -> ConfigOverlay:
    """Merge layers left to right; a later layer overrides only the fields it sets."""
    merged: dict[str, object] = {}
    for layer in layers:
        merged.update(
            {
                name: getattr(layer, name)
                for name in layer.model_fields_set
                if getattr(layer, name) is not None
            }
        )
    return ConfigOverlay.model_validate(merged)


__all__ = [
    "ConfigOverlay",
    "find_forbidden_overlay_keys",
    "merge_config_overlays",
    "parse_config_overlay",
]
