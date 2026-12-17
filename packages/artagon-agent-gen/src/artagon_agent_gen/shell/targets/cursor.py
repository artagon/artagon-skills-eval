"""Cursor v2 ArtifactEmitter emitting `.cursor/agents/<slug>.md` with YAML frontmatter."""

from __future__ import annotations

from typing import Literal, assert_never

from artagon_agent_gen.domain.agents.body import (
    FileRoleBody,
    MarkdownRoleBody,
    StructuredRoleBody,
    TemplateRoleBody,
)
from artagon_agent_gen.domain.agents.policies import ReadOnlyPolicy
from artagon_agent_gen.domain.agents.spec import AgentBundle, AgentTemplate
from artagon_agent_gen.domain.agents.targets.ide import CursorTargetConfig
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.harnesses.registry import HARNESS_REGISTRY
from artagon_agent_gen.domain.hooks.models import OperatorTrustContext
from artagon_agent_gen.domain.primitives import KebabSlug, Sha256Hex
from artagon_agent_gen.ports.emitter import EmissionResult
from artagon_agent_gen.ports.templates import TemplatePort
from artagon_agent_gen.shell.targets._shared import (
    RichTemplateRenderer,
    TargetCompileOutput,
    dump_yaml_frontmatter,
    extract_mcp_servers,
    make_compiled_artifact,
)
from artagon_agent_gen.shims.paths import (
    check_no_control_or_surrogate,
    check_no_machine_local_paths,
)


def _validate_rendered_cursor_body(rendered: str) -> str:
    try:
        check_no_control_or_surrogate(rendered, allow_lf_tab=True)
        check_no_machine_local_paths(rendered)
    except ValueError as exc:
        raise DomainError(
            "Rendered agent body failed output safety validation",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.TEMPLATE_RENDER_ERROR,
        ) from exc
    if not rendered.strip():
        raise DomainError(
            "Rendered agent body must not be empty",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.TEMPLATE_RENDER_ERROR,
        )
    return rendered.strip("\n") + "\n"


def _cursor_mcp_tool(_server: object, tool: object) -> str:
    return f"MCP `{tool}`"


def _cursor_skill_ref(slug: object) -> str:
    return f"`{slug}`"


def _render_cursor_template(
    spec: AgentTemplate,
    body: TemplateRoleBody,
    templates: TemplatePort,
) -> str:
    if isinstance(templates, RichTemplateRenderer):
        rich_vars: dict[str, object] = {
            "target": HarnessId.CURSOR.value,
            "agent": {
                "slug": str(spec.slug),
                "description": spec.description,
                "skills": [str(s) for s in spec.skills],
            },
            "tools": [],
            "policy": spec.policy.model_dump(mode="json"),
            "mcp_servers": list(extract_mcp_servers(spec)),
            "vars": {str(k): str(v) for k, v in sorted(body.template_vars.items())},
            "mcp_tool": _cursor_mcp_tool,
            "skill_ref": _cursor_skill_ref,
        }
        rendered = templates.render_rich(body.template, rich_vars)
    else:
        flat_vars: dict[str, str] = {
            "target": HarnessId.CURSOR.value,
            "agent_slug": str(spec.slug),
            "agent_description": spec.description,
            **{str(k): str(v) for k, v in sorted(body.template_vars.items())},
        }
        rendered = templates.render(body.template, flat_vars)
    return _validate_rendered_cursor_body(rendered)


def _render_cursor_body(spec: AgentTemplate, templates: TemplatePort) -> str:
    body = spec.body
    match body:
        case MarkdownRoleBody() | StructuredRoleBody():
            return body.static_source_text().strip("\n") + "\n"
        case TemplateRoleBody():
            return _render_cursor_template(spec, body, templates)
        case FileRoleBody():
            raise DomainError(
                "FileRoleBody must be resolved through a confined ReadRoot before rendering",
                exit_code=ExitCode.IO_CONFIG,
                reason_code=ReasonCode.IO_CONFIG_ERROR,
            )
    assert_never(body)


def _build_cursor_frontmatter(
    spec: AgentTemplate,
    meta: CursorTargetConfig,
) -> dict[str, object]:
    fm: dict[str, object] = {
        "name": str(spec.slug),
        "description": meta.description_override or spec.description,
        "model": meta.model,
    }
    if isinstance(spec.policy, ReadOnlyPolicy):
        fm["readonly"] = True
    return fm


def _default_cursor_agent_rel_path(slug: str) -> str:
    agents_dir = HARNESS_REGISTRY[HarnessId.CURSOR].paths["agents"].project[0]
    return f"{agents_dir}/{slug}.md"


class CursorEmitter:
    """ArtifactEmitter targeting Cursor Markdown subagents (`.cursor/agents/<slug>.md`)."""

    @property
    def target(self) -> Literal[HarnessId.CURSOR]:
        return HarnessId.CURSOR

    @property
    def harness(self) -> str:
        return HarnessId.CURSOR.value

    @property
    def surface(self) -> str:
        return "agents"

    def extract_meta(self, spec: AgentTemplate) -> CursorTargetConfig:
        if spec.overrides.cursor is not None:
            return spec.overrides.cursor
        return CursorTargetConfig()

    def compile_agent(
        self,
        spec: AgentTemplate,
        meta: CursorTargetConfig,
        *,
        templates: TemplatePort,
        trust: OperatorTrustContext,
        bundle_name: KebabSlug | None = None,
        bundle_sha256: Sha256Hex | None = None,
    ) -> TargetCompileOutput:
        _ = (trust, bundle_name, bundle_sha256)
        slug = str(spec.slug)
        body = _render_cursor_body(spec, templates)
        fm = _build_cursor_frontmatter(spec, meta)
        rel_path = (
            str(meta.output_path)
            if meta.output_path is not None
            else _default_cursor_agent_rel_path(slug)
        )
        artifact = make_compiled_artifact(
            rel_path=rel_path,
            text=dump_yaml_frontmatter(fm, body),
            target=HarnessId.CURSOR,
            agent=slug,
        )
        return TargetCompileOutput(artifacts=(artifact,))

    def emit(
        self,
        spec: AgentTemplate,
        meta: CursorTargetConfig,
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


__all__ = [
    "CursorEmitter",
    "CursorTargetConfig",
]
