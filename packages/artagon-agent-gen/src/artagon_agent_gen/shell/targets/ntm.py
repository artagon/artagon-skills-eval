"""NTM Personas v2 ArtifactEmitter (`assets/personas/<slug>.md` + bundle `ntm/personas.toml`)."""

from __future__ import annotations

from artagon_agent_gen.domain.agents.capabilities import McpTool
from artagon_agent_gen.domain.agents.spec import AgentBundle, AgentTemplate
from artagon_agent_gen.domain.agents.targets.ntm import NtmPersonaConfig
from artagon_agent_gen.domain.harnesses.ids import AgentTargetId, HarnessId
from artagon_agent_gen.domain.hooks.models import OperatorTrustContext
from artagon_agent_gen.domain.primitives import KebabSlug, Sha256Hex
from artagon_agent_gen.ports.emitter import EmissionResult
from artagon_agent_gen.ports.templates import TemplatePort
from artagon_agent_gen.shell.targets._ntm_toml import (
    check_ntm_rendered_text,
    render_ntm_personas_toml,
    resolve_native_toml_path,
)
from artagon_agent_gen.shell.targets._shared import (
    CompiledArtifact,
    ProjectionWarning,
    TargetCompileOutput,
    make_compiled_artifact,
    render_role_body,
)


def _format_stage1_part(role_slug: str, rendered_body: str) -> str:
    stripped = rendered_body.strip("\n")
    if stripped.startswith("# "):
        return stripped + "\n"
    return f"# Role: {role_slug}\n\n{stripped}\n"


def _collect_ntm_warnings(spec: AgentTemplate) -> tuple[ProjectionWarning, ...]:
    slug = str(spec.slug)
    warnings: list[ProjectionWarning] = []
    if spec.capabilities:
        warnings.append(
            ProjectionWarning(
                target=HarnessId.NTM,
                agent=slug,
                code="ntm_tools_not_enforced",
                severity="info",
                field_path="capabilities",
                message="NTM personas carry role text only and do not grant or deny tools; permissions come from NTM host mode.",
            )
        )
    if any(isinstance(cap, McpTool) for cap in spec.capabilities):
        warnings.append(
            ProjectionWarning(
                target=HarnessId.NTM,
                agent=slug,
                code="ntm_mcp_not_enforced",
                severity="info",
                field_path="capabilities",
                message="NTM personas omit MCP server wiring; configure MCP access in host/worker-resources.",
            )
        )
    return tuple(warnings)


class NtmEmitter:
    """ArtifactEmitter targeting Stage-1 NTM persona Markdown parts and bundle personas.toml."""

    @property
    def target(self) -> AgentTargetId:
        return HarnessId.NTM

    @property
    def harness(self) -> str:
        return HarnessId.NTM.value

    @property
    def surface(self) -> str:
        return "agents"

    def extract_meta(self, spec: AgentTemplate) -> NtmPersonaConfig:
        return spec.overrides.ntm if spec.overrides.ntm is not None else NtmPersonaConfig()

    def compile_agent(
        self,
        spec: AgentTemplate,
        meta: NtmPersonaConfig,
        *,
        templates: TemplatePort,
        trust: OperatorTrustContext,
        bundle_name: KebabSlug | None = None,
        bundle_sha256: Sha256Hex | None = None,
    ) -> TargetCompileOutput:
        _ = (trust, bundle_name, bundle_sha256)
        slug = str(spec.slug)
        role_slug = meta.role_slug or slug
        rendered = render_role_body(spec, HarnessId.NTM, (), templates=templates)
        part_text = _format_stage1_part(role_slug, rendered)
        check_ntm_rendered_text(part_text, meta.max_part_bytes)

        artifacts: list[CompiledArtifact] = []
        if meta.emit_part:
            rel_path = (
                str(meta.part_output_path)
                if meta.part_output_path is not None
                else f"assets/personas/{role_slug}.md"
            )
            artifacts.append(
                make_compiled_artifact(
                    rel_path=rel_path,
                    text=part_text,
                    target=HarnessId.NTM,
                    agent=slug,
                )
            )
        return TargetCompileOutput(
            artifacts=tuple(artifacts),
            warnings=_collect_ntm_warnings(spec),
        )

    def emit(
        self,
        spec: AgentTemplate,
        meta: NtmPersonaConfig,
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
        _ = trust
        ntm_agents = [
            (spec, self.extract_meta(spec))
            for spec in bundle.agents
            if HarnessId.NTM in spec.targets and self.extract_meta(spec).emit_native_toml
        ]
        if not ntm_agents:
            return TargetCompileOutput()
        toml_text = render_ntm_personas_toml(bundle, ntm_agents, templates=templates)
        toml_path = resolve_native_toml_path(bundle, ntm_agents)
        artifact = make_compiled_artifact(
            rel_path=toml_path,
            text=toml_text,
            target=HarnessId.NTM,
            agent=str(bundle.name),
        )
        return TargetCompileOutput(artifacts=(artifact,))


__all__ = ["NtmEmitter"]
