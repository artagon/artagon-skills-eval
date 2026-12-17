"""Canonical v2 AgentOverrides, AgentTemplate, ManifestSyncConfig, and AgentBundle ADTs."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Final, Literal, cast

from pydantic import Field, StrictBool, field_validator, model_validator

from artagon_agent_gen.domain.agents._spec_validators import (
    validate_ntm_constraints,
    validate_ro_antigravity,
    validate_ro_cao,
    validate_ro_claude,
    validate_ro_codex,
)
from artagon_agent_gen.domain.agents.body import RoleBody
from artagon_agent_gen.domain.agents.capabilities import CapabilitySet, ToolCapability
from artagon_agent_gen.domain.agents.policies import (
    AccessPolicy,
    ReadOnlyPolicy,
    validate_capabilities_against_policy,
)
from artagon_agent_gen.domain.agents.targets.antigravity import AntigravityTargetConfig
from artagon_agent_gen.domain.agents.targets.cao import (
    CaoProfileConfig,
    validate_cao_stdio_mcp_trust,
)
from artagon_agent_gen.domain.agents.targets.claude import (
    ClaudeTargetConfig,
    project_claude_agent_hooks,
)
from artagon_agent_gen.domain.agents.targets.codex import (
    CodexTargetConfig,
    validate_codex_stdio_mcp_trust,
)
from artagon_agent_gen.domain.agents.targets.copilot import (
    CopilotTargetConfig,
    validate_copilot_stdio_mcp_trust,
)
from artagon_agent_gen.domain.agents.targets.ide import (
    AntigravityIdeTargetConfig,
    CursorTargetConfig,
)
from artagon_agent_gen.domain.agents.targets.kimi_opencode_gemini import (
    GeminiTargetConfig,
    KimiTargetConfig,
    OpenCodeTargetConfig,
)
from artagon_agent_gen.domain.agents.targets.ntm import (
    NtmPersonaConfig,
    NtmPersonaSetDef,
)
from artagon_agent_gen.domain.base import FrozenBase
from artagon_agent_gen.domain.harnesses.ids import (
    ACTIVE_AGENT_TARGETS,
    AgentTargetId,
    HarnessId,
    parse_harness_id,
)
from artagon_agent_gen.domain.hooks.models import OperatorTrustContext
from artagon_agent_gen.domain.hooks.projector import ProjectedHooks
from artagon_agent_gen.domain.primitives import (
    AgentSlug,
    KebabSlug,
    RawSafeRelPath,
    SafeRelPath,
    Sha256Hex,
    SingleLineDescription,
)

DEFAULT_AGENT_TARGETS: Final[tuple[AgentTargetId, ...]] = (
    HarnessId.CLAUDE,
    HarnessId.ANTIGRAVITY,
    HarnessId.COPILOT,
    HarnessId.CODEX,
)

_AGENT_TARGET_LOOKUP: Final[Mapping[HarnessId, AgentTargetId]] = MappingProxyType(
    {target: target for target in ACTIVE_AGENT_TARGETS}
)


def _default_read_only_policy() -> ReadOnlyPolicy:
    return ReadOnlyPolicy(kind="read_only")


def _parse_agent_target(item: object) -> AgentTargetId:
    match item:
        case HarnessId() | str():
            resolved = parse_harness_id(item)
        case _:
            raise ValueError("Target entry must be a string or HarnessId")
    target = _AGENT_TARGET_LOOKUP.get(resolved)
    if target is None:
        raise ValueError("Harness is not an active agent target")
    return target


def _normalize_targets(value: object) -> object:
    if not isinstance(value, (list, tuple)):
        return value
    seq = cast("Sequence[object]", value)
    out: list[AgentTargetId] = []
    for item in seq:
        target = _parse_agent_target(item)
        if target in out:
            raise ValueError("AgentTemplate.targets must not contain duplicate targets")
        out.append(target)
    return tuple(out)


class AgentOverrides(FrozenBase):
    """Typed container of per-target configuration overrides across all 11 active targets."""

    claude: ClaudeTargetConfig | None = None
    antigravity: AntigravityTargetConfig | None = None
    copilot: CopilotTargetConfig | None = None
    codex: CodexTargetConfig | None = None
    kimi: KimiTargetConfig | None = None
    opencode: OpenCodeTargetConfig | None = None
    gemini: GeminiTargetConfig | None = None
    ntm: NtmPersonaConfig | None = None
    cao: CaoProfileConfig | None = None
    cursor: CursorTargetConfig | None = None
    antigravity_ide: AntigravityIdeTargetConfig | None = None


class ManifestSyncConfig(FrozenBase):
    """Selective plugin manifest sync paths for bundle-level compilation."""

    claude_plugin_json: SafeRelPath = RawSafeRelPath(".claude-plugin/plugin.json")
    generic_plugin_json: SafeRelPath = RawSafeRelPath(".plugin/plugin.json")
    copilot_plugin_json: SafeRelPath = RawSafeRelPath(".copilot-plugin/plugin.json")
    copilot_agents_dir: SingleLineDescription = "./com.github.copilot/agents/"


def _validate_read_only_overrides(overrides: AgentOverrides, policy: ReadOnlyPolicy) -> None:
    if overrides.codex is not None:
        validate_ro_codex(overrides.codex, policy)
    if overrides.claude is not None:
        validate_ro_claude(overrides.claude)
    if overrides.antigravity is not None:
        validate_ro_antigravity(overrides.antigravity, policy)
    if overrides.antigravity_ide is not None:
        validate_ro_antigravity(overrides.antigravity_ide, policy)
    if overrides.cao is not None:
        validate_ro_cao(overrides.cao, policy)


class AgentTemplate(FrozenBase):
    """Canonical v2 multi-harness agent definition template with cross-target invariants."""

    slug: AgentSlug
    description: SingleLineDescription
    policy: AccessPolicy = Field(default_factory=_default_read_only_policy)
    capabilities: tuple[ToolCapability, ...] = ()
    skills: tuple[KebabSlug, ...] = ()
    body: RoleBody
    targets: tuple[AgentTargetId, ...] = DEFAULT_AGENT_TARGETS
    overrides: AgentOverrides = Field(default_factory=AgentOverrides)

    @field_validator("capabilities", mode="before")
    @classmethod
    def _coerce_capability_set(cls, value: object) -> object:
        if isinstance(value, CapabilitySet):
            return value.to_tuple()
        return value

    @field_validator("targets", mode="before")
    @classmethod
    def _normalize_target_entries(cls, value: object) -> object:
        return _normalize_targets(value)

    @field_validator("targets")
    @classmethod
    def _require_non_empty_targets(
        cls,
        value: tuple[AgentTargetId, ...],
    ) -> tuple[AgentTargetId, ...]:
        if not value:
            raise ValueError("AgentTemplate must declare at least one compilation target")
        return value

    @field_validator("skills")
    @classmethod
    def _validate_unique_skills(cls, value: tuple[KebabSlug, ...]) -> tuple[KebabSlug, ...]:
        if len(set(value)) != len(value):
            raise ValueError("AgentTemplate.skills must not contain duplicate skill names")
        return value

    @model_validator(mode="after")
    def _validate_cross_field_invariants(self) -> AgentTemplate:
        validate_capabilities_against_policy(self.capabilities, self.policy)
        if isinstance(self.policy, ReadOnlyPolicy):
            _validate_read_only_overrides(self.overrides, self.policy)
        if HarnessId.NTM in self.targets or self.overrides.ntm is not None:
            validate_ntm_constraints(str(self.slug), self.body, self.overrides.ntm)
        return self


def enforce_agent_executable_trust(
    template: AgentTemplate,
    *,
    bundle_name: KebabSlug | None,
    bundle_sha256: Sha256Hex | None,
    trust: OperatorTrustContext,
) -> ProjectedHooks | None:
    """Enforce unified hook and project-scope stdio MCP trust across an AgentTemplate."""
    projected_hooks: ProjectedHooks | None = None
    if template.overrides.claude is not None:
        projected_hooks = project_claude_agent_hooks(
            template.overrides.claude,
            bundle_name=bundle_name,
            bundle_sha256=bundle_sha256,
            trust=trust,
        )
    if template.overrides.codex is not None:
        validate_codex_stdio_mcp_trust(template.overrides.codex, trust=trust)
    if template.overrides.copilot is not None:
        validate_copilot_stdio_mcp_trust(template.overrides.copilot, trust=trust)
    if template.overrides.cao is not None:
        validate_cao_stdio_mcp_trust(template.overrides.cao, trust=trust)
    return projected_hooks


class AgentBundle(FrozenBase):
    """Collection of canonical v2 AgentTemplate definitions (schema agent-gen/v2)."""

    schema_version: Literal["agent-gen/v2"] = "agent-gen/v2"
    name: KebabSlug
    description: SingleLineDescription | None = None
    agents: tuple[AgentTemplate, ...] = Field(min_length=1)
    manifest_sync: ManifestSyncConfig = Field(default_factory=ManifestSyncConfig)
    ntm_persona_sets: tuple[NtmPersonaSetDef, ...] = ()
    ntm_native_toml_path: SafeRelPath = RawSafeRelPath("ntm/personas.toml")
    ntm_include_swarm_member_base: StrictBool = True

    @model_validator(mode="after")
    def _validate_unique_agents(self) -> AgentBundle:
        slugs = [str(agent.slug) for agent in self.agents]
        if len(slugs) != len(set(slugs)):
            raise ValueError("AgentBundle must not contain duplicate agent slugs")
        return self


__all__ = [
    "DEFAULT_AGENT_TARGETS",
    "AgentBundle",
    "AgentOverrides",
    "AgentTemplate",
    "ManifestSyncConfig",
    "enforce_agent_executable_trust",
]
