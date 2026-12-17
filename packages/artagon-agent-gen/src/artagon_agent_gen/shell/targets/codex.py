"""OpenAI Codex v2 ArtifactEmitter emitting TOML agents and optional openai.yaml sidecars."""

from __future__ import annotations

from artagon_agent_gen.domain.agents.spec import AgentBundle, AgentTemplate
from artagon_agent_gen.domain.agents.targets.codex import (
    CodexTargetConfig,
    validate_codex_stdio_mcp_trust,
)
from artagon_agent_gen.domain.harnesses.ids import AgentTargetId, HarnessId
from artagon_agent_gen.domain.hooks.models import OperatorTrustContext
from artagon_agent_gen.domain.primitives import KebabSlug, Sha256Hex
from artagon_agent_gen.ports.emitter import EmissionResult
from artagon_agent_gen.ports.templates import TemplatePort
from artagon_agent_gen.shell.targets._codex_render import render_codex_toml, render_skill_sidecar
from artagon_agent_gen.shell.targets._shared import (
    CompiledArtifact,
    ProjectionWarning,
    TargetCompileOutput,
    make_compiled_artifact,
    render_role_body,
)


def _collect_codex_warnings(
    spec: AgentTemplate,
    meta: CodexTargetConfig,
) -> tuple[ProjectionWarning, ...]:
    slug = str(spec.slug)
    warnings: list[ProjectionWarning] = []
    if meta.scope == "plugin_staged":
        warnings.append(
            ProjectionWarning(
                target=HarnessId.CODEX,
                agent=slug,
                code="codex_plugin_staged_standalone",
                severity="info",
                field_path="overrides.codex.scope",
                message="Codex plugins have no manifest 'agents' component; staged standalone TOML for copy to .codex/agents/.",
            )
        )
    warnings.append(
        ProjectionWarning(
            target=HarnessId.CODEX,
            agent=slug,
            code="codex_sandbox_inheritance_drift",
            severity="info",
            field_path="overrides.codex.permissions",
            message="Codex >=0.166 subagents may inherit parent sandbox/approval settings; enforce via host session or CAO -c flags.",
        )
    )
    return tuple(warnings)


class CodexEmitter:
    """ArtifactEmitter targeting OpenAI Codex TOML agents and optional openai.yaml sidecars."""

    @property
    def target(self) -> AgentTargetId:
        return HarnessId.CODEX

    @property
    def harness(self) -> str:
        return HarnessId.CODEX.value

    @property
    def surface(self) -> str:
        return "agents"

    def extract_meta(self, spec: AgentTemplate) -> CodexTargetConfig:
        return spec.overrides.codex if spec.overrides.codex is not None else CodexTargetConfig()

    def compile_agent(
        self,
        spec: AgentTemplate,
        meta: CodexTargetConfig,
        *,
        templates: TemplatePort,
        trust: OperatorTrustContext,
        bundle_name: KebabSlug | None = None,
        bundle_sha256: Sha256Hex | None = None,
    ) -> TargetCompileOutput:
        _ = (bundle_name, bundle_sha256)
        validate_codex_stdio_mcp_trust(meta, trust=trust)
        slug = str(spec.slug)
        body = render_role_body(spec, HarnessId.CODEX, (), templates=templates)
        rel_path = (
            str(meta.output_path) if meta.output_path is not None else f"codex/agents/{slug}.toml"
        )
        artifacts: list[CompiledArtifact] = [
            make_compiled_artifact(
                rel_path=rel_path,
                text=render_codex_toml(spec, meta, body),
                target=HarnessId.CODEX,
                agent=slug,
            )
        ]
        if meta.emit_skill_sidecar and meta.skill_sidecar is not None:
            sidecar_path = (
                str(meta.skill_sidecar_path)
                if meta.skill_sidecar_path is not None
                else f"skills/{slug}/agents/openai.yaml"
            )
            artifacts.append(
                make_compiled_artifact(
                    rel_path=sidecar_path,
                    text=render_skill_sidecar(meta.skill_sidecar),
                    target=HarnessId.CODEX,
                    agent=slug,
                )
            )
        return TargetCompileOutput(
            artifacts=tuple(artifacts),
            warnings=_collect_codex_warnings(spec, meta),
        )

    def emit(
        self,
        spec: AgentTemplate,
        meta: CodexTargetConfig,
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


__all__ = ["CodexEmitter"]
