"""OpenCode (1.19.x) v2 ArtifactEmitter merging all SubagentSpawn permissions deterministically."""

from __future__ import annotations

from collections.abc import Mapping

from artagon_agent_gen.domain.agents.capabilities import project_capabilities
from artagon_agent_gen.domain.agents.policies import (
    OpenCodePermissionValue,
    derive_opencode_permissions,
)
from artagon_agent_gen.domain.agents.spec import AgentBundle, AgentTemplate
from artagon_agent_gen.domain.agents.targets.kimi_opencode_gemini import OpenCodeTargetConfig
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


def _thaw_opencode_permissions(
    perms: Mapping[str, OpenCodePermissionValue],
) -> dict[str, object]:
    out: dict[str, object] = {}
    for key in sorted(perms):
        val = perms[key]
        if isinstance(val, Mapping):
            out[key] = {sub_key: val[sub_key] for sub_key in sorted(val)}
        else:
            out[key] = val
    return out


def _build_opencode_frontmatter(
    spec: AgentTemplate,
    meta: OpenCodeTargetConfig,
) -> dict[str, object]:
    fm: dict[str, object] = {
        "description": meta.description_override or spec.description,
        "mode": meta.mode,
    }
    perms = _thaw_opencode_permissions(derive_opencode_permissions(spec.capabilities, spec.policy))
    optional_pairs: tuple[tuple[str, object | None], ...] = (
        ("model", meta.model),
        ("temperature", meta.temperature),
        ("top_p", meta.top_p),
        ("steps", meta.steps),
        ("permission", perms or None),
        ("disable", meta.disable),
        ("hidden", meta.hidden),
        ("color", meta.color),
    )
    for key, val in optional_pairs:
        if val is not None:
            fm[key] = val
    return fm


class OpenCodeEmitter:
    """ArtifactEmitter targeting OpenCode `opencode/agents/<slug>.md` Markdown agents."""

    @property
    def target(self) -> AgentTargetId:
        return HarnessId.OPENCODE

    @property
    def harness(self) -> str:
        return HarnessId.OPENCODE.value

    @property
    def surface(self) -> str:
        return "agents"

    def extract_meta(self, spec: AgentTemplate) -> OpenCodeTargetConfig:
        if spec.overrides.opencode is not None:
            return spec.overrides.opencode
        return OpenCodeTargetConfig()

    def compile_agent(
        self,
        spec: AgentTemplate,
        meta: OpenCodeTargetConfig,
        *,
        templates: TemplatePort,
        trust: OperatorTrustContext,
        bundle_name: KebabSlug | None = None,
        bundle_sha256: Sha256Hex | None = None,
    ) -> TargetCompileOutput:
        _ = (trust, bundle_name, bundle_sha256)
        slug = str(spec.slug)
        tools = project_capabilities(spec.capabilities, HarnessId.OPENCODE)
        body = render_role_body(spec, HarnessId.OPENCODE, tools, templates=templates)
        fm = _build_opencode_frontmatter(spec, meta)
        rel_path = (
            str(meta.output_path) if meta.output_path is not None else f"opencode/agents/{slug}.md"
        )
        artifact = make_compiled_artifact(
            rel_path=rel_path,
            text=dump_yaml_frontmatter(fm, body),
            target=HarnessId.OPENCODE,
            agent=slug,
        )
        return TargetCompileOutput(artifacts=(artifact,))

    def emit(
        self,
        spec: AgentTemplate,
        meta: OpenCodeTargetConfig,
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


__all__ = ["OpenCodeEmitter"]
