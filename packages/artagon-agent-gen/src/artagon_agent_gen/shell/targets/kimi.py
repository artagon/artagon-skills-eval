"""Kimi Code (2.7.2) v2 ArtifactEmitter (Claude reuse, standalone Markdown, and legacy YAML)."""

from __future__ import annotations

from artagon_agent_gen.domain.agents.capabilities import (
    project_capabilities,
    project_legacy_kimi_capability,
)
from artagon_agent_gen.domain.agents.policies import ReadOnlyPolicy, derive_claude_disallowed_tools
from artagon_agent_gen.domain.agents.spec import AgentBundle, AgentTemplate
from artagon_agent_gen.domain.agents.targets.kimi_opencode_gemini import KimiTargetConfig
from artagon_agent_gen.domain.harnesses.ids import AgentTargetId, HarnessId
from artagon_agent_gen.domain.hooks.models import OperatorTrustContext
from artagon_agent_gen.domain.primitives import KebabSlug, Sha256Hex
from artagon_agent_gen.ports.emitter import EmissionResult
from artagon_agent_gen.ports.templates import TemplatePort
from artagon_agent_gen.shell.targets._shared import (
    CompiledArtifact,
    ProjectionWarning,
    TargetCompileOutput,
    dedupe_preserve_order,
    dump_yaml_frontmatter,
    make_compiled_artifact,
    render_role_body,
    safe_yaml_dump,
)


def _build_kimi_frontmatter(
    spec: AgentTemplate,
    meta: KimiTargetConfig,
    tools: tuple[str, ...],
) -> dict[str, object]:
    fm: dict[str, object] = {
        "name": str(spec.slug),
        "description": meta.description_override or spec.description,
    }
    if meta.when_to_use is not None:
        fm["whenToUse"] = meta.when_to_use
    if meta.override:
        fm["override"] = True
    if meta.model_preference is not None:
        fm["model_preference"] = meta.model_preference
    if tools:
        fm["tools"] = list(tools)
    disallowed = list(derive_claude_disallowed_tools(spec.policy))
    if disallowed:
        fm["disallowedTools"] = disallowed
    if meta.subagents is not None:
        fm["subagents"] = [str(sub) for sub in meta.subagents]
    return fm


def _compile_legacy_kimi_yaml(
    spec: AgentTemplate,
    meta: KimiTargetConfig,
    body: str,
) -> tuple[CompiledArtifact, CompiledArtifact]:
    slug = str(spec.slug)
    legacy_tools: list[str] = []
    for cap in spec.capabilities:
        legacy_tools.extend(project_legacy_kimi_capability(cap))
    agent_doc: dict[str, object] = {
        "name": slug,
        "description": meta.description_override or spec.description,
        "system_prompt_path": f"{slug}.md",
    }
    deduped = dedupe_preserve_order(legacy_tools)
    if deduped:
        agent_doc["tools"] = deduped
    if isinstance(spec.policy, ReadOnlyPolicy):
        agent_doc["exclude_tools"] = [
            "kimi_cli.tools.file:WriteFile",
            "kimi_cli.tools.file:StrReplaceFile",
        ]
    yaml_text = safe_yaml_dump({"version": 1, "agent": agent_doc})
    return (
        make_compiled_artifact(
            rel_path=f"kimi/legacy/{slug}.yaml",
            text=yaml_text,
            target=HarnessId.KIMI,
            agent=slug,
        ),
        make_compiled_artifact(
            rel_path=f"kimi/legacy/{slug}.md",
            text=body,
            target=HarnessId.KIMI,
            agent=slug,
        ),
    )


class KimiEmitter:
    """ArtifactEmitter targeting Kimi Code Markdown agents (reuse_claude_md default)."""

    @property
    def target(self) -> AgentTargetId:
        return HarnessId.KIMI

    @property
    def harness(self) -> str:
        return HarnessId.KIMI.value

    @property
    def surface(self) -> str:
        return "agents"

    def extract_meta(self, spec: AgentTemplate) -> KimiTargetConfig:
        return spec.overrides.kimi if spec.overrides.kimi is not None else KimiTargetConfig()

    def compile_agent(
        self,
        spec: AgentTemplate,
        meta: KimiTargetConfig,
        *,
        templates: TemplatePort,
        trust: OperatorTrustContext,
        bundle_name: KebabSlug | None = None,
        bundle_sha256: Sha256Hex | None = None,
    ) -> TargetCompileOutput:
        _ = (trust, bundle_name, bundle_sha256)
        slug = str(spec.slug)
        if not meta.emit_standalone_md and not meta.emit_legacy_yaml:
            warning = ProjectionWarning(
                target=HarnessId.KIMI,
                agent=slug,
                code="kimi_reuses_claude_artifact",
                severity="info",
                field_path="overrides.kimi.emit_standalone_md",
                message="Kimi Code 2.7.2 reuses Claude Code Markdown agents directly; set emit_standalone_md=True to emit a separate Kimi file.",
            )
            return TargetCompileOutput(warnings=(warning,))

        tools = project_capabilities(spec.capabilities, HarnessId.KIMI)
        body = render_role_body(spec, HarnessId.KIMI, tools, templates=templates)
        artifacts: list[CompiledArtifact] = []
        if meta.emit_standalone_md:
            rel_path = (
                str(meta.output_path) if meta.output_path is not None else f"kimi/agents/{slug}.md"
            )
            fm = _build_kimi_frontmatter(spec, meta, tools)
            artifacts.append(
                make_compiled_artifact(
                    rel_path=rel_path,
                    text=dump_yaml_frontmatter(fm, body),
                    target=HarnessId.KIMI,
                    agent=slug,
                )
            )
        if meta.emit_legacy_yaml:
            artifacts.extend(_compile_legacy_kimi_yaml(spec, meta, body))
        return TargetCompileOutput(artifacts=tuple(artifacts))

    def emit(
        self,
        spec: AgentTemplate,
        meta: KimiTargetConfig,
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


__all__ = ["KimiEmitter"]
