"""Strict 6-key agentskills.io frontmatter and re-exported harness extensions."""

from __future__ import annotations

from typing import Annotated, Final

from pydantic import AfterValidator, AliasChoices, Field, StrictStr, field_validator

from artagon_agent_gen.domain.base import FrozenBase
from artagon_agent_gen.domain.collections import (
    JsonValue,
    PersistentMap,
    pmap_empty,
    pmap_from,
)
from artagon_agent_gen.domain.primitives import SafeText, SingleLineDescription
from artagon_agent_gen.domain.skills._extensions import (
    ClaudeSkillExtension,
    CopilotSkillExtension,
    KimiSkillExtension,
    project_claude_skill_hooks,
    validate_non_empty_tokens,
)
from artagon_agent_gen.domain.skills._parsed_frontmatter import (
    CLAUDE_EXTENSION_KEYS,
    COPILOT_EXTENSION_KEYS,
    CORE_SPEC_KEYS,
    KIMI_EXTENSION_KEYS,
    KNOWN_EXTENSION_KEYS,
    ParsedSkillFrontmatter,
)
from artagon_agent_gen.domain.skills.names import (
    SkillLicense,
    SpecSkillName,
    skill_license_text,
)
from artagon_agent_gen.shims.paths import (
    check_no_control_or_surrogate,
    check_no_machine_local_paths,
)

SKILL_COMPATIBILITY_MAX_LENGTH: Final[int] = 500


def _validate_compatibility(value: str) -> str:
    check_no_control_or_surrogate(value, allow_lf_tab=False)
    check_no_machine_local_paths(value)
    if not value.strip():
        raise ValueError("Compatibility must not be empty or whitespace-only")
    return value


type SkillCompatibility = Annotated[
    StrictStr,
    Field(min_length=1, max_length=SKILL_COMPATIBILITY_MAX_LENGTH),
    AfterValidator(_validate_compatibility),
]


def _empty_metadata_map() -> PersistentMap[StrictStr, SingleLineDescription]:
    return pmap_empty()


class SkillFrontmatterSpec(FrozenBase):
    """Strict 6-key agentskills.io canonical emission model (extra='forbid')."""

    name: SpecSkillName
    description: SingleLineDescription
    license: SkillLicense | None = None
    compatibility: SkillCompatibility | None = None
    metadata: PersistentMap[StrictStr, SingleLineDescription] = Field(
        default_factory=_empty_metadata_map
    )
    allowed_tools: tuple[SafeText, ...] = Field(
        default=(),
        validation_alias=AliasChoices("allowed-tools", "allowed_tools"),
        serialization_alias="allowed-tools",
    )

    @field_validator("metadata")
    @classmethod
    def _validate_metadata_keys(
        cls,
        value: PersistentMap[StrictStr, SingleLineDescription],
    ) -> PersistentMap[StrictStr, SingleLineDescription]:
        for key in value:
            check_no_control_or_surrogate(key, allow_lf_tab=False)
            if not key.strip():
                raise ValueError("Skill metadata keys must not be empty or whitespace-only")
        return value

    @field_validator("allowed_tools")
    @classmethod
    def _validate_allowed_tools(cls, value: tuple[SafeText, ...]) -> tuple[SafeText, ...]:
        return validate_non_empty_tokens(value)

    def to_wire_dict(self) -> dict[str, object]:
        """Serialize to the canonical 6-key agentskills.io frontmatter wire dictionary."""
        out: dict[str, object] = {
            "name": str(self.name),
            "description": self.description,
        }
        if self.license is not None:
            out["license"] = skill_license_text(self.license)
        if self.compatibility is not None:
            out["compatibility"] = self.compatibility
        if self.metadata:
            out["metadata"] = {k: self.metadata[k] for k in sorted(self.metadata)}
        if self.allowed_tools:
            out["allowed-tools"] = " ".join(self.allowed_tools)
        return out


def _collect_claude_ext_entries(ext: ClaudeSkillExtension) -> dict[str, JsonValue]:
    entries: dict[str, JsonValue] = {}
    scalars: tuple[tuple[str, JsonValue | None], ...] = (
        ("when_to_use", ext.when_to_use),
        ("argument-hint", ext.argument_hint),
        ("disable-model-invocation", ext.disable_model_invocation),
        ("user-invocable", ext.user_invocable),
        ("model", ext.model),
        ("effort", ext.effort),
        ("context", ext.context),
        ("agent", ext.agent),
        ("background", ext.background),
        ("shell", ext.shell),
    )
    for key, val in scalars:
        if val is not None:
            entries[key] = val
    for key, seq in (
        ("arguments", ext.arguments),
        ("disallowed-tools", ext.disallowed_tools),
        ("paths", ext.paths),
    ):
        if seq:
            entries[key] = tuple(seq)
    if ext.hooks:
        entries["hooks"] = pmap_from({"rule_count": len(ext.hooks)})
    return entries


def parsed_from_spec(
    spec: SkillFrontmatterSpec,
    *,
    claude_ext: ClaudeSkillExtension | None = None,
) -> ParsedSkillFrontmatter:
    """Lift a validated SkillFrontmatterSpec (and optional Claude extension) for linting."""
    meta: PersistentMap[StrictStr, JsonValue] | None = (
        pmap_from({k: v for k, v in spec.metadata.items()}) if spec.metadata else None
    )
    ext_map: PersistentMap[StrictStr, JsonValue] = (
        pmap_from(_collect_claude_ext_entries(claude_ext))
        if claude_ext is not None
        else pmap_empty()
    )
    return ParsedSkillFrontmatter(
        name=str(spec.name),
        description=spec.description,
        license=skill_license_text(spec.license) if spec.license is not None else None,
        compatibility=spec.compatibility,
        metadata=meta,
        allowed_tools=" ".join(spec.allowed_tools) if spec.allowed_tools else None,
        extensions=ext_map,
    )


__all__ = [
    "CLAUDE_EXTENSION_KEYS",
    "COPILOT_EXTENSION_KEYS",
    "CORE_SPEC_KEYS",
    "KIMI_EXTENSION_KEYS",
    "KNOWN_EXTENSION_KEYS",
    "SKILL_COMPATIBILITY_MAX_LENGTH",
    "ClaudeSkillExtension",
    "CopilotSkillExtension",
    "KimiSkillExtension",
    "ParsedSkillFrontmatter",
    "SkillCompatibility",
    "SkillFrontmatterSpec",
    "parsed_from_spec",
    "project_claude_skill_hooks",
]
