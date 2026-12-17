"""Typed 5-domain Pydantic DSL builder functions and immutable agent composition helpers."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Literal

from artagon_agent_gen.domain.agents.body import MarkdownRoleBody, RoleBody
from artagon_agent_gen.domain.agents.builder import AgentBuilder
from artagon_agent_gen.domain.agents.capabilities import CapabilitySet, ToolCapability
from artagon_agent_gen.domain.agents.policies import AccessPolicy, ReadOnlyPolicy
from artagon_agent_gen.domain.agents.spec import (
    DEFAULT_AGENT_TARGETS,
    AgentBundle,
    AgentOverrides,
    AgentTemplate,
    ManifestSyncConfig,
)
from artagon_agent_gen.domain.agents.targets.antigravity import AntigravityTargetConfig
from artagon_agent_gen.domain.agents.targets.cao import CaoProfileConfig
from artagon_agent_gen.domain.agents.targets.claude import ClaudeTargetConfig
from artagon_agent_gen.domain.agents.targets.codex import CodexTargetConfig
from artagon_agent_gen.domain.agents.targets.copilot import CopilotTargetConfig
from artagon_agent_gen.domain.agents.targets.kimi_opencode_gemini import (
    GeminiTargetConfig,
    KimiTargetConfig,
    OpenCodeTargetConfig,
)
from artagon_agent_gen.domain.agents.targets.ntm import NtmPersonaConfig, NtmPersonaSetDef
from artagon_agent_gen.domain.collections import pmap_from
from artagon_agent_gen.domain.config.scope import ProjectScope, UserScope
from artagon_agent_gen.domain.harnesses.ids import (
    ACTIVE_MCP_TARGETS,
    AgentTargetId,
    HarnessId,
    McpTargetId,
)
from artagon_agent_gen.domain.hooks.models import HookBundle, HookRule
from artagon_agent_gen.domain.mcp.bundle import McpBundleScope, McpBundleSpec
from artagon_agent_gen.domain.mcp.policy import McpPolicySpec
from artagon_agent_gen.domain.mcp.servers import McpServerSpec
from artagon_agent_gen.domain.primitives import (
    KebabSlug,
    RawAgentSlug,
    RawKebabSlug,
    RawMcpServerKey,
    RawSafeRelPath,
)
from artagon_agent_gen.domain.skills.template import SkillBundle, SkillTemplate
from artagon_agent_gen.domain.templates.bundle import PluginBundle
from artagon_agent_gen.domain.templates.commands import CommandTemplate
from artagon_agent_gen.domain.templates.marketplace import MarketplaceSpec
from artagon_agent_gen.domain.templates.plugins import PluginManifestSpec
from artagon_agent_gen.domain.templates.rules import RuleTemplate


def _coerce_body(body: RoleBody | str) -> RoleBody:
    if isinstance(body, str):
        return MarkdownRoleBody(kind="markdown", markdown=body)
    return body


def _coerce_capabilities(
    capabilities: CapabilitySet | Iterable[ToolCapability],
) -> tuple[ToolCapability, ...]:
    if isinstance(capabilities, CapabilitySet):
        return capabilities.to_tuple()
    return tuple(capabilities)


def _materialize_agent(base: AgentTemplate | AgentBuilder) -> AgentTemplate:
    return base.build() if isinstance(base, AgentBuilder) else base


def define_agent(
    slug: str,
    description: str,
    *,
    body: RoleBody | str,
    policy: AccessPolicy | None = None,
    capabilities: CapabilitySet | Iterable[ToolCapability] = (),
    skills: Iterable[str] = (),
    targets: Iterable[AgentTargetId] = DEFAULT_AGENT_TARGETS,
    overrides: AgentOverrides | None = None,
) -> AgentTemplate:
    """Construct a validated AgentTemplate directly from typed Python DSL arguments."""
    return AgentTemplate(
        slug=RawAgentSlug(slug),
        description=description,
        policy=ReadOnlyPolicy(kind="read_only") if policy is None else policy,
        capabilities=_coerce_capabilities(capabilities),
        skills=tuple(RawKebabSlug(skill) for skill in skills),
        body=_coerce_body(body),
        targets=tuple(targets),
        overrides=AgentOverrides() if overrides is None else overrides,
    )


def define_bundle(
    name: str,
    agents: Iterable[AgentTemplate | AgentBuilder],
    *,
    description: str | None = None,
    manifest_sync: ManifestSyncConfig | None = None,
    ntm_persona_sets: Iterable[NtmPersonaSetDef] = (),
    ntm_native_toml_path: str = "ntm/personas.toml",
    ntm_include_swarm_member_base: bool = True,
) -> AgentBundle:
    """Construct a validated v2 AgentBundle from AgentTemplate or AgentBuilder items."""
    built = tuple(_materialize_agent(item) for item in agents)
    return AgentBundle(
        name=RawKebabSlug(name),
        description=description,
        agents=built,
        manifest_sync=ManifestSyncConfig() if manifest_sync is None else manifest_sync,
        ntm_persona_sets=tuple(ntm_persona_sets),
        ntm_native_toml_path=RawSafeRelPath(ntm_native_toml_path),
        ntm_include_swarm_member_base=ntm_include_swarm_member_base,
    )


def define_mcp_bundle(
    *,
    servers: Mapping[str, McpServerSpec],
    scope: McpBundleScope | Literal["project", "user"] | None = None,
    providers: Iterable[McpTargetId] = ACTIVE_MCP_TARGETS,
    policy: McpPolicySpec | None = None,
    allow_literal_secrets: bool = False,
) -> McpBundleSpec:
    """Construct a validated McpBundleSpec with typed scope and server map."""
    if scope is None or scope == "user":
        eff_scope: McpBundleScope = UserScope(kind="user")
    elif scope == "project":
        eff_scope = ProjectScope(kind="project")
    else:
        eff_scope = scope
    server_map = pmap_from({RawMcpServerKey(k): v for k, v in servers.items()})
    return McpBundleSpec(
        scope=eff_scope,
        providers=tuple(providers),
        servers=server_map,
        policy=McpPolicySpec() if policy is None else policy,
        allow_literal_secrets=allow_literal_secrets,
    )


def define_hook_bundle(
    name: str,
    rules: Iterable[HookRule],
    *,
    description: str | None = None,
) -> HookBundle:
    """Construct a validated HookBundle from declarative HookRule entries."""
    return HookBundle(
        name=RawKebabSlug(name),
        description=description,
        rules=tuple(rules),
    )


def define_skill_bundle(
    name: str,
    skills: Iterable[SkillTemplate],
    *,
    description: str | None = None,
) -> SkillBundle:
    """Construct a validated `skill-gen/v1` SkillBundle from SkillTemplate entries."""
    return SkillBundle(
        name=RawKebabSlug(name),
        description=description,
        skills=tuple(skills),
    )


def define_plugin_bundle(
    *,
    manifest: PluginManifestSpec,
    commands: Iterable[CommandTemplate] = (),
    rules: Iterable[RuleTemplate] = (),
    hooks: Iterable[HookBundle] = (),
    marketplace: MarketplaceSpec | None = None,
) -> PluginBundle:
    """Construct a validated `plugin-gen/v2` PluginBundle."""
    return PluginBundle(
        manifest=manifest,
        commands=tuple(commands),
        rules=tuple(rules),
        hooks=tuple(hooks),
        marketplace=marketplace,
    )


def _merge_skills(
    existing: tuple[KebabSlug, ...],
    skills: Iterable[str] | None,
    extra_skills: Iterable[str],
) -> tuple[KebabSlug, ...]:
    base_skills = existing if skills is None else tuple(RawKebabSlug(s) for s in skills)
    seen = set(base_skills)
    merged = list(base_skills)
    for item in extra_skills:
        kebab = RawKebabSlug(item)
        if kebab not in seen:
            seen.add(kebab)
            merged.append(kebab)
    return tuple(merged)


def extend_agent(
    base: AgentTemplate | AgentBuilder,
    *,
    slug: str | None = None,
    description: str | None = None,
    policy: AccessPolicy | None = None,
    capabilities: CapabilitySet | Iterable[ToolCapability] | None = None,
    extra_capabilities: CapabilitySet | Iterable[ToolCapability] = (),
    skills: Iterable[str] | None = None,
    extra_skills: Iterable[str] = (),
    body: RoleBody | str | None = None,
    targets: Iterable[AgentTargetId] | None = None,
    overrides: AgentOverrides | None = None,
) -> AgentTemplate:
    """Immutably derive a new validated AgentTemplate from an existing base template."""
    tpl = _materialize_agent(base)
    base_caps = tpl.capabilities if capabilities is None else _coerce_capabilities(capabilities)
    merged_caps = (*base_caps, *_coerce_capabilities(extra_capabilities))
    return tpl.evolve(
        slug=tpl.slug if slug is None else RawAgentSlug(slug),
        description=tpl.description if description is None else description,
        policy=tpl.policy if policy is None else policy,
        capabilities=merged_caps,
        skills=_merge_skills(tpl.skills, skills, extra_skills),
        body=tpl.body if body is None else _coerce_body(body),
        targets=tpl.targets if targets is None else tuple(targets),
        overrides=tpl.overrides if overrides is None else overrides,
    )


def with_overrides(
    base: AgentTemplate | AgentBuilder,
    *,
    claude: ClaudeTargetConfig | None = None,
    antigravity: AntigravityTargetConfig | None = None,
    copilot: CopilotTargetConfig | None = None,
    codex: CodexTargetConfig | None = None,
    kimi: KimiTargetConfig | None = None,
    opencode: OpenCodeTargetConfig | None = None,
    gemini: GeminiTargetConfig | None = None,
    ntm: NtmPersonaConfig | None = None,
    cao: CaoProfileConfig | None = None,
) -> AgentTemplate:
    """Merge per-target overrides onto an AgentTemplate and ensure overridden targets are active."""
    tpl = _materialize_agent(base)
    entries: tuple[tuple[str, AgentTargetId, object | None], ...] = (
        ("claude", HarnessId.CLAUDE, claude),
        ("antigravity", HarnessId.ANTIGRAVITY, antigravity),
        ("copilot", HarnessId.COPILOT, copilot),
        ("codex", HarnessId.CODEX, codex),
        ("kimi", HarnessId.KIMI, kimi),
        ("opencode", HarnessId.OPENCODE, opencode),
        ("gemini", HarnessId.GEMINI, gemini),
        ("ntm", HarnessId.NTM, ntm),
        ("cao", HarnessId.CAO, cao),
    )
    updates: dict[str, object] = {}
    targets = list(tpl.targets)
    for field_name, target_id, cfg in entries:
        if cfg is not None:
            updates[field_name] = cfg
            if target_id not in targets:
                targets.append(target_id)
    if not updates:
        return tpl
    merged_overrides = tpl.overrides.evolve(**updates)
    return tpl.evolve(overrides=merged_overrides, targets=tuple(targets))


__all__ = [
    "define_agent",
    "define_bundle",
    "define_hook_bundle",
    "define_mcp_bundle",
    "define_plugin_bundle",
    "define_skill_bundle",
    "extend_agent",
    "with_overrides",
]
