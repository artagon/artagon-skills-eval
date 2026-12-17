"""Exhaustive RoleBody rendering and target-native MCP/skill citation helpers."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Protocol, assert_never, runtime_checkable

from artagon_agent_gen.domain.agents.body import (
    FileRoleBody,
    MarkdownRoleBody,
    StructuredRoleBody,
    TemplateRoleBody,
)
from artagon_agent_gen.domain.agents.capabilities import McpTool
from artagon_agent_gen.domain.agents.spec import AgentTemplate
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import AgentTargetId, HarnessId
from artagon_agent_gen.domain.result import AgentResult, Error, ok, structural_details
from artagon_agent_gen.ports.filesystem import ReadFilesystemPort, ReadRoot
from artagon_agent_gen.ports.templates import TemplatePort
from artagon_agent_gen.shims.paths import (
    check_no_control_or_surrogate,
    check_no_machine_local_paths,
)


@runtime_checkable
class RichTemplateRenderer(Protocol):
    """Optional extension on TemplatePort supporting structured context dicts and pure helpers."""

    def render_rich(self, template: str, variables: Mapping[str, object]) -> str: ...


def format_mcp_tool(target: AgentTargetId, server: str, tool: str) -> str:
    """Render an MCP tool citation in the native syntax of the target harness."""
    match target:
        case HarnessId.CLAUDE | HarnessId.KIMI:
            return f"`mcp__{server}__{tool}`"
        case HarnessId.COPILOT:
            return f"`{server}/{tool}`"
        case HarnessId.OPENCODE:
            return f"`{server}_{tool}`"
        case HarnessId.GEMINI:
            return f"`mcp_{server}_{tool}`"
        case HarnessId.CAO:
            return f"`@{server}`" if tool == "*" else f"`@{server}/{tool}`"
        case (
            HarnessId.ANTIGRAVITY
            | HarnessId.CODEX
            | HarnessId.NTM
            | HarnessId.CURSOR
            | HarnessId.ANTIGRAVITY_IDE
        ):
            return f"MCP `{tool}`"
    assert_never(target)


def format_skill_ref(target: AgentTargetId, slug: str) -> str:
    """Render a skill reference in the native syntax of the target harness."""
    if target is HarnessId.CODEX:
        return f"`${slug}`"
    return f"`{slug}`"


def extract_mcp_servers(spec: AgentTemplate) -> tuple[str, ...]:
    """Return unique MCP server keys referenced by an AgentTemplate's capabilities."""
    ordered: list[str] = []
    seen: set[str] = set()
    for cap in spec.capabilities:
        if isinstance(cap, McpTool):
            srv = str(cap.server)
            if srv not in seen:
                seen.add(srv)
                ordered.append(srv)
    return tuple(ordered)


def _make_mcp_tool_helper(target: AgentTargetId) -> Callable[[object, object], str]:
    def _helper(server: object, tool: object) -> str:
        return format_mcp_tool(target, str(server), str(tool))

    return _helper


def _make_skill_ref_helper(target: AgentTargetId) -> Callable[[object], str]:
    def _helper(slug: object) -> str:
        return format_skill_ref(target, str(slug))

    return _helper


def _validate_rendered_body(rendered: str) -> str:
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


def _render_template_body(
    spec: AgentTemplate,
    body: TemplateRoleBody,
    target: AgentTargetId,
    tools: tuple[str, ...],
    templates: TemplatePort,
) -> str:
    if isinstance(templates, RichTemplateRenderer):
        rich_vars: dict[str, object] = {
            "target": target.value,
            "agent": {
                "slug": str(spec.slug),
                "description": spec.description,
                "skills": [str(s) for s in spec.skills],
            },
            "tools": list(tools),
            "policy": spec.policy.model_dump(mode="json"),
            "mcp_servers": list(extract_mcp_servers(spec)),
            "vars": {str(k): str(v) for k, v in sorted(body.template_vars.items())},
            "mcp_tool": _make_mcp_tool_helper(target),
            "skill_ref": _make_skill_ref_helper(target),
        }
        rendered = templates.render_rich(body.template, rich_vars)
    else:
        flat_vars: dict[str, str] = {
            "target": target.value,
            "agent_slug": str(spec.slug),
            "agent_description": spec.description,
            **{str(k): str(v) for k, v in sorted(body.template_vars.items())},
        }
        rendered = templates.render(body.template, flat_vars)
    return _validate_rendered_body(rendered)


def resolve_file_role_body(
    body: FileRoleBody,
    *,
    read_root: ReadRoot,
    fs: ReadFilesystemPort,
) -> AgentResult[MarkdownRoleBody | TemplateRoleBody]:
    """Load a FileRoleBody strictly through a confined ReadRoot capability."""
    snap_res = fs.read_snapshot(read_root, body.path)
    if isinstance(snap_res, Error):
        return Error(snap_res.error)
    snap = snap_res.ok
    if not snap.exists or snap.content is None:
        return Error(
            DomainError(
                "Referenced FileRoleBody file does not exist under confined ReadRoot",
                exit_code=ExitCode.IO_CONFIG,
                reason_code=ReasonCode.IO_CONFIG_ERROR,
                details=structural_details(file=str(body.path)),
            )
        )
    try:
        text = snap.content.decode("utf-8")
    except UnicodeDecodeError:
        return Error(
            DomainError(
                "Referenced FileRoleBody file is not valid UTF-8",
                exit_code=ExitCode.VALIDATION,
                reason_code=ReasonCode.SCHEMA_PARSE_ERROR,
                details=structural_details(file=str(body.path)),
            )
        )
    if "\r" in text:
        return Error(
            DomainError(
                "Referenced FileRoleBody file contains forbidden CR/CRLF line endings",
                exit_code=ExitCode.VALIDATION,
                reason_code=ReasonCode.VALIDATION_FAILED,
                details=structural_details(file=str(body.path)),
            )
        )
    if body.template:
        return ok(
            TemplateRoleBody(kind="template", template=text, template_vars=body.template_vars)
        )
    return ok(MarkdownRoleBody(kind="markdown", markdown=text))


def render_role_body(
    spec: AgentTemplate,
    target: AgentTargetId,
    tools: tuple[str, ...],
    *,
    templates: TemplatePort,
    read_root: ReadRoot | None = None,
    fs: ReadFilesystemPort | None = None,
) -> str:
    """Exhaustively render any discriminated RoleBody variant with LF-only trailing newline."""
    body = spec.body
    match body:
        case MarkdownRoleBody() | StructuredRoleBody():
            return body.static_source_text().strip("\n") + "\n"
        case TemplateRoleBody():
            return _render_template_body(spec, body, target, tools, templates)
        case FileRoleBody():
            if read_root is None or fs is None:
                raise DomainError(
                    "FileRoleBody must be resolved through a confined ReadRoot before rendering",
                    exit_code=ExitCode.IO_CONFIG,
                    reason_code=ReasonCode.IO_CONFIG_ERROR,
                    details=structural_details(file=str(body.path)),
                )
            resolved = resolve_file_role_body(body, read_root=read_root, fs=fs)
            if isinstance(resolved, Error):
                raise resolved.error
            materialized = resolved.ok
            if isinstance(materialized, TemplateRoleBody):
                return _render_template_body(spec, materialized, target, tools, templates)
            return _validate_rendered_body(materialized.markdown)
    assert_never(body)


__all__ = [
    "RichTemplateRenderer",
    "extract_mcp_servers",
    "format_mcp_tool",
    "format_skill_ref",
    "render_role_body",
    "resolve_file_role_body",
]
