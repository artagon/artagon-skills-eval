"""Gemini CLI (0.71.x) v2 ArtifactEmitter (`gemini/agents/<slug>.md`)."""

from __future__ import annotations

from artagon_agent_gen.domain.agents.capabilities import project_capabilities
from artagon_agent_gen.domain.agents.spec import AgentBundle, AgentTemplate
from artagon_agent_gen.domain.agents.targets.kimi_opencode_gemini import GeminiTargetConfig
from artagon_agent_gen.domain.harnesses.ids import AgentTargetId, HarnessId
from artagon_agent_gen.domain.hooks.models import OperatorTrustContext
from artagon_agent_gen.domain.primitives import KebabSlug, Sha256Hex
from artagon_agent_gen.ports.emitter import EmissionResult
from artagon_agent_gen.ports.templates import TemplatePort
from artagon_agent_gen.shell.targets._shared import (
    TargetCompileOutput,
    dump_yaml_frontmatter,
    make_compiled_artifact,
    render_role_body,
)


def _build_gemini_frontmatter(
    spec: AgentTemplate,
    meta: GeminiTargetConfig,
    tools: tuple[str, ...],
) -> dict[str, object]:
    fm: dict[str, object] = {
        "name": str(spec.slug),
        "description": meta.description_override or spec.description,
        "kind": meta.kind,
    }
    if tools:
        fm["tools"] = list(tools)
    fm["model"] = meta.model
    fm["temperature"] = meta.temperature
    fm["max_turns"] = meta.max_turns
    fm["timeout_mins"] = meta.timeout_mins
    if meta.kind == "remote" and meta.agent_card_url is not None:
        fm["agent_card_url"] = meta.agent_card_url
    return fm


class GeminiEmitter:
    """ArtifactEmitter targeting Gemini CLI `gemini/agents/<slug>.md` subagents."""

    @property
    def target(self) -> AgentTargetId:
        return HarnessId.GEMINI

    @property
    def harness(self) -> str:
        return HarnessId.GEMINI.value

    @property
    def surface(self) -> str:
        return "agents"

    def extract_meta(self, spec: AgentTemplate) -> GeminiTargetConfig:
        return spec.overrides.gemini if spec.overrides.gemini is not None else GeminiTargetConfig()

    def compile_agent(
        self,
        spec: AgentTemplate,
        meta: GeminiTargetConfig,
        *,
        templates: TemplatePort,
        trust: OperatorTrustContext,
        bundle_name: KebabSlug | None = None,
        bundle_sha256: Sha256Hex | None = None,
    ) -> TargetCompileOutput:
        _ = (trust, bundle_name, bundle_sha256)
        slug = str(spec.slug)
        tools = project_capabilities(spec.capabilities, HarnessId.GEMINI)
        body = render_role_body(spec, HarnessId.GEMINI, tools, templates=templates)
        fm = _build_gemini_frontmatter(spec, meta, tools)
        rel_path = (
            str(meta.output_path) if meta.output_path is not None else f"gemini/agents/{slug}.md"
        )
        artifact = make_compiled_artifact(
            rel_path=rel_path,
            text=dump_yaml_frontmatter(fm, body),
            target=HarnessId.GEMINI,
            agent=slug,
        )
        return TargetCompileOutput(artifacts=(artifact,))

    def emit(
        self,
        spec: AgentTemplate,
        meta: GeminiTargetConfig,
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


__all__ = ["GeminiEmitter"]
