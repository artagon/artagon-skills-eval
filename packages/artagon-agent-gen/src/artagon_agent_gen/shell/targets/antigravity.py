"""Antigravity CLI (agy) v2 ArtifactEmitter with strict 3-key plugin frontmatter."""

from __future__ import annotations

from artagon_agent_gen.domain.agents.capabilities import project_capabilities
from artagon_agent_gen.domain.agents.spec import AgentBundle, AgentTemplate
from artagon_agent_gen.domain.agents.targets.antigravity import AntigravityTargetConfig
from artagon_agent_gen.domain.harnesses.ids import AgentTargetId, HarnessId
from artagon_agent_gen.domain.hooks.models import OperatorTrustContext
from artagon_agent_gen.domain.primitives import KebabSlug, Sha256Hex
from artagon_agent_gen.ports.emitter import EmissionResult
from artagon_agent_gen.ports.templates import TemplatePort
from artagon_agent_gen.shell.targets._shared import (
    ProjectionWarning,
    TargetCompileOutput,
    dump_yaml_frontmatter,
    make_compiled_artifact,
    render_role_body,
)


def _workspace_frontmatter_pairs(
    meta: AntigravityTargetConfig,
    tools: tuple[str, ...],
) -> tuple[tuple[str, object | None], ...]:
    skill_list = [str(skill) for skill in meta.skills] if meta.skills else None
    plugin_list = [str(plugin) for plugin in meta.plugins] if meta.plugins else None
    tool_list = list(tools) if (meta.emit_tools and tools) else None
    return (
        ("tools", tool_list),
        ("mainAgent", meta.main_agent),
        ("subagent", meta.subagent),
        ("commandExecutionPolicy", meta.command_execution_policy),
        ("skills", skill_list),
        ("plugins", plugin_list),
    )


def _build_antigravity_frontmatter(
    spec: AgentTemplate,
    meta: AntigravityTargetConfig,
    tools: tuple[str, ...],
) -> dict[str, object]:
    fm: dict[str, object] = {
        "name": str(spec.slug),
        "description": meta.description_override or spec.description,
        "model": meta.model,
    }
    if meta.scope == "plugin":
        return fm
    for key, val in _workspace_frontmatter_pairs(meta, tools):
        if val is not None:
            fm[key] = val
    return fm


class AntigravityEmitter:
    """ArtifactEmitter targeting Antigravity CLI Markdown agents (`agents/<slug>.md`)."""

    @property
    def target(self) -> AgentTargetId:
        return HarnessId.ANTIGRAVITY

    @property
    def harness(self) -> str:
        return HarnessId.ANTIGRAVITY.value

    @property
    def surface(self) -> str:
        return "agents"

    def extract_meta(self, spec: AgentTemplate) -> AntigravityTargetConfig:
        if spec.overrides.antigravity is not None:
            return spec.overrides.antigravity
        return AntigravityTargetConfig()

    def compile_agent(
        self,
        spec: AgentTemplate,
        meta: AntigravityTargetConfig,
        *,
        templates: TemplatePort,
        trust: OperatorTrustContext,
        bundle_name: KebabSlug | None = None,
        bundle_sha256: Sha256Hex | None = None,
    ) -> TargetCompileOutput:
        _ = (trust, bundle_name, bundle_sha256)
        slug = str(spec.slug)
        tools = project_capabilities(spec.capabilities, HarnessId.ANTIGRAVITY)
        body = render_role_body(spec, HarnessId.ANTIGRAVITY, tools, templates=templates)
        fm = _build_antigravity_frontmatter(spec, meta, tools)
        rel_path = str(meta.output_path) if meta.output_path is not None else f"agents/{slug}.md"

        warnings: tuple[ProjectionWarning, ...] = ()
        if meta.scope == "plugin" and spec.capabilities:
            warnings = (
                ProjectionWarning(
                    target=HarnessId.ANTIGRAVITY,
                    agent=slug,
                    code="agy_plugin_tools_stripped",
                    severity="info",
                    field_path="capabilities",
                    message="Antigravity plugin scope emits strict {name, description, model}; tools are enforced by prompt and host policy.",
                    remediation="Acknowledge 'agy_plugin_tools_stripped' for plugin bundles or switch scope to 'workspace'.",
                ),
            )

        artifact = make_compiled_artifact(
            rel_path=rel_path,
            text=dump_yaml_frontmatter(fm, body),
            target=HarnessId.ANTIGRAVITY,
            agent=slug,
        )
        return TargetCompileOutput(artifacts=(artifact,), warnings=warnings)

    def emit(
        self,
        spec: AgentTemplate,
        meta: AntigravityTargetConfig,
        *,
        templates: TemplatePort,
    ) -> EmissionResult:
        return self.compile_agent(
            spec,
            meta,
            templates=templates,
            trust=OperatorTrustContext(),
        ).to_emission_result()

    def compile_bundle_extras(
        self,
        bundle: AgentBundle,
        *,
        templates: TemplatePort,
        trust: OperatorTrustContext,
    ) -> TargetCompileOutput:
        _ = (bundle, templates, trust)
        return TargetCompileOutput()


__all__ = ["AntigravityEmitter"]
