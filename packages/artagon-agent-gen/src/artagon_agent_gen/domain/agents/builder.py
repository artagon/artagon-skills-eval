"""Frozen slotted AgentBuilder using validated .evolve() and ergonomic kind tags."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace

from artagon_agent_gen.domain.agents.body import (
    MarkdownRoleBody,
    RoleBody,
    RoleSection,
    StructuredRoleBody,
    TemplateRoleBody,
)
from artagon_agent_gen.domain.agents.capabilities import CapabilitySet, ToolCapability
from artagon_agent_gen.domain.agents.policies import (
    DEFAULT_DENY_GLOBS,
    AccessPolicy,
    FullWritePolicy,
    ReadOnlyPolicy,
    RestrictedWritePolicy,
)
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
from artagon_agent_gen.domain.harnesses.ids import AgentTargetId, HarnessId
from artagon_agent_gen.domain.primitives import (
    RawAgentSlug,
    RawKebabSlug,
    RawSafeRelPath,
    SafeRelPath,
)


def _default_read_only() -> ReadOnlyPolicy:
    return ReadOnlyPolicy(kind="read_only")


def _to_safe_paths(globs: Iterable[str]) -> tuple[SafeRelPath, ...]:
    return tuple(RawSafeRelPath(pat) for pat in globs)


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentBuilder:
    """Immutable fluent builder producing a validated v2 AgentTemplate."""

    slug: str
    description: str
    policy: AccessPolicy = field(default_factory=_default_read_only)
    capabilities: tuple[ToolCapability, ...] = ()
    skills: tuple[str, ...] = ()
    body: RoleBody | None = None
    targets: tuple[AgentTargetId, ...] = DEFAULT_AGENT_TARGETS
    overrides: AgentOverrides = field(default_factory=AgentOverrides)

    @classmethod
    def from_template(cls, template: AgentTemplate) -> AgentBuilder:
        """Create an immutable AgentBuilder initialized from an existing AgentTemplate."""
        return cls(
            slug=str(template.slug),
            description=template.description,
            policy=template.policy,
            capabilities=template.capabilities,
            skills=tuple(str(skill) for skill in template.skills),
            body=template.body,
            targets=template.targets,
            overrides=template.overrides,
        )

    def with_description(self, description: str) -> AgentBuilder:
        return replace(self, description=description)

    def with_policy(self, policy: AccessPolicy) -> AgentBuilder:
        return replace(self, policy=policy)

    def read_only(
        self,
        *,
        allow_read_only_shell: bool = True,
        allow_scratch_reports: tuple[str, ...] = (),
    ) -> AgentBuilder:
        policy = ReadOnlyPolicy(
            kind="read_only",
            allow_read_only_shell=allow_read_only_shell,
            allow_scratch_reports=_to_safe_paths(allow_scratch_reports),
        )
        return replace(self, policy=policy)

    def restricted_write(
        self,
        *writable_globs: str,
        deny_globs: tuple[str, ...] | None = None,
        allow_shell_write: bool = False,
        allow_destructive_mcp: bool = False,
    ) -> AgentBuilder:
        resolved_deny = DEFAULT_DENY_GLOBS if deny_globs is None else _to_safe_paths(deny_globs)
        policy = RestrictedWritePolicy(
            kind="restricted_write",
            writable_globs=_to_safe_paths(writable_globs),
            deny_globs=resolved_deny,
            allow_shell_write=allow_shell_write,
            allow_destructive_mcp=allow_destructive_mcp,
        )
        return replace(self, policy=policy)

    def full_write(
        self,
        *,
        deny_globs: tuple[str, ...] | None = None,
        allow_shell_write: bool = True,
        allow_destructive_mcp: bool = False,
    ) -> AgentBuilder:
        resolved_deny = DEFAULT_DENY_GLOBS if deny_globs is None else _to_safe_paths(deny_globs)
        policy = FullWritePolicy(
            kind="full_write",
            deny_globs=resolved_deny,
            allow_shell_write=allow_shell_write,
            allow_destructive_mcp=allow_destructive_mcp,
        )
        return replace(self, policy=policy)

    def with_capabilities(
        self,
        capabilities: CapabilitySet | Iterable[ToolCapability],
    ) -> AgentBuilder:
        caps = (
            capabilities.to_tuple()
            if isinstance(capabilities, CapabilitySet)
            else tuple(capabilities)
        )
        return replace(self, capabilities=caps)

    def with_skills(self, *skills: str) -> AgentBuilder:
        return replace(self, skills=skills)

    def with_body(self, body: RoleBody) -> AgentBuilder:
        return replace(self, body=body)

    def with_markdown(self, markdown: str) -> AgentBuilder:
        return replace(self, body=MarkdownRoleBody(kind="markdown", markdown=markdown))

    def with_template(
        self,
        template: str,
        *,
        template_vars: Mapping[str, str] | None = None,
    ) -> AgentBuilder:
        body = TemplateRoleBody(
            kind="template",
            template=template,
            template_vars=pmap_from(template_vars or {}),
        )
        return replace(self, body=body)

    def with_sections(
        self,
        *sections: tuple[str, str] | RoleSection,
        title: str | None = None,
        intro: str | None = None,
    ) -> AgentBuilder:
        built = tuple(
            item if isinstance(item, RoleSection) else RoleSection(heading=item[0], content=item[1])
            for item in sections
        )
        body = StructuredRoleBody(kind="structured", title=title, intro=intro, sections=built)
        return replace(self, body=body)

    def with_targets(self, *targets: AgentTargetId) -> AgentBuilder:
        return replace(self, targets=targets)

    def _with_override(self, field_name: str, cfg: object, target: AgentTargetId) -> AgentBuilder:
        updated = self.overrides.evolve(**{field_name: cfg})
        targets = self.targets if target in self.targets else (*self.targets, target)
        return replace(self, overrides=updated, targets=targets)

    def with_claude(self, config: ClaudeTargetConfig) -> AgentBuilder:
        return self._with_override("claude", config, HarnessId.CLAUDE)

    def with_antigravity(self, config: AntigravityTargetConfig) -> AgentBuilder:
        return self._with_override("antigravity", config, HarnessId.ANTIGRAVITY)

    def with_copilot(self, config: CopilotTargetConfig) -> AgentBuilder:
        return self._with_override("copilot", config, HarnessId.COPILOT)

    def with_codex(self, config: CodexTargetConfig) -> AgentBuilder:
        return self._with_override("codex", config, HarnessId.CODEX)

    def with_kimi(self, config: KimiTargetConfig) -> AgentBuilder:
        return self._with_override("kimi", config, HarnessId.KIMI)

    def with_opencode(self, config: OpenCodeTargetConfig) -> AgentBuilder:
        return self._with_override("opencode", config, HarnessId.OPENCODE)

    def with_gemini(self, config: GeminiTargetConfig) -> AgentBuilder:
        return self._with_override("gemini", config, HarnessId.GEMINI)

    def with_ntm(self, config: NtmPersonaConfig) -> AgentBuilder:
        return self._with_override("ntm", config, HarnessId.NTM)

    def with_cao(self, config: CaoProfileConfig) -> AgentBuilder:
        return self._with_override("cao", config, HarnessId.CAO)

    def build(self) -> AgentTemplate:
        """Validate and materialize the configured AgentTemplate."""
        if self.body is None:
            raise ValueError("AgentBuilder requires a body before build()")
        return AgentTemplate(
            slug=RawAgentSlug(self.slug),
            description=self.description,
            policy=self.policy,
            capabilities=self.capabilities,
            skills=tuple(RawKebabSlug(skill) for skill in self.skills),
            body=self.body,
            targets=self.targets,
            overrides=self.overrides,
        )


def agent(slug: str, description: str) -> AgentBuilder:
    """Start a fluent immutable AgentBuilder."""
    return AgentBuilder(slug=slug, description=description)


def agent_bundle(
    name: str,
    *agents: AgentTemplate | AgentBuilder,
    description: str | None = None,
    manifest_sync: ManifestSyncConfig | None = None,
    ntm_persona_sets: tuple[NtmPersonaSetDef, ...] = (),
    ntm_native_toml_path: str = "ntm/personas.toml",
    ntm_include_swarm_member_base: bool = True,
) -> AgentBundle:
    """Assemble a validated v2 AgentBundle from AgentTemplate or AgentBuilder items."""
    built = tuple(item.build() if isinstance(item, AgentBuilder) else item for item in agents)
    return AgentBundle(
        name=RawKebabSlug(name),
        description=description,
        agents=built,
        manifest_sync=manifest_sync if manifest_sync is not None else ManifestSyncConfig(),
        ntm_persona_sets=ntm_persona_sets,
        ntm_native_toml_path=RawSafeRelPath(ntm_native_toml_path),
        ntm_include_swarm_member_base=ntm_include_swarm_member_base,
    )


__all__ = [
    "AgentBuilder",
    "agent",
    "agent_bundle",
]
