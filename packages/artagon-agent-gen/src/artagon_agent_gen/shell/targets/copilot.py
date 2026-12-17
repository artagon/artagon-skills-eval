"""GitHub Copilot v2 ArtifactEmitter (.agent.md) enforcing 30,000-char cap and stdio trust."""

from __future__ import annotations

from typing import assert_never

from artagon_agent_gen.domain.agents.capabilities import project_capabilities
from artagon_agent_gen.domain.agents.spec import AgentBundle, AgentTemplate
from artagon_agent_gen.domain.agents.targets.copilot import (
    CopilotHandoff,
    CopilotTargetConfig,
    validate_copilot_stdio_mcp_trust,
)
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import AgentTargetId, HarnessId
from artagon_agent_gen.domain.hooks.models import OperatorTrustContext
from artagon_agent_gen.domain.mcp.servers import (
    McpServerSpec,
    SseMcpServer,
    StdioMcpServer,
    StreamableHttpMcpServer,
)
from artagon_agent_gen.domain.primitives import KebabSlug, Sha256Hex
from artagon_agent_gen.ports.emitter import EmissionResult
from artagon_agent_gen.ports.templates import TemplatePort
from artagon_agent_gen.shell.targets._shared import (
    TargetCompileOutput,
    dump_yaml_frontmatter,
    format_secret_map,
    make_compiled_artifact,
    render_role_body,
)


def _serialize_handoff(handoff: CopilotHandoff) -> dict[str, object]:
    item: dict[str, object] = {
        "label": handoff.label,
        "agent": handoff.agent,
        "prompt": handoff.prompt,
        "send": handoff.send,
    }
    if handoff.model is not None:
        item["model"] = handoff.model
    return item


def _attach_copilot_mcp_common(out: dict[str, object], srv: McpServerSpec) -> None:
    if srv.tool_filter.enabled_tools is not None:
        out["tools"] = [str(tool) for tool in srv.tool_filter.enabled_tools]
    timeout = srv.timeouts.tool_timeout_sec or srv.timeouts.startup_timeout_sec
    if timeout is not None:
        out["timeout"] = timeout


def _serialize_copilot_mcp_server(srv: McpServerSpec) -> dict[str, object]:
    match srv:
        case StdioMcpServer():
            out: dict[str, object] = {"type": "stdio", "command": str(srv.command)}
            if srv.args:
                out["args"] = [str(arg) for arg in srv.args]
            if srv.env:
                out["env"] = format_secret_map(srv.env)
            _attach_copilot_mcp_common(out, srv)
            return out
        case StreamableHttpMcpServer() | SseMcpServer():
            out = {"type": srv.transport, "url": srv.url}
            headers = format_secret_map(srv.headers)
            if srv.bearer_token_env_var is not None:
                headers["Authorization"] = f"Bearer ${{{srv.bearer_token_env_var}}}"
            if headers:
                out["headers"] = headers
            _attach_copilot_mcp_common(out, srv)
            return out
    assert_never(srv)


def _append_copilot_extras(fm: dict[str, object], meta: CopilotTargetConfig) -> None:
    if meta.agents is not None:
        fm["agents"] = list(meta.agents)
    if meta.handoffs:
        fm["handoffs"] = [_serialize_handoff(h) for h in meta.handoffs]
    if meta.argument_hint is not None:
        fm["argument-hint"] = meta.argument_hint
    if meta.metadata:
        fm["metadata"] = {str(k): str(meta.metadata[k]) for k in sorted(meta.metadata)}
    if meta.scope != "plugin" and meta.mcp_servers:
        fm["mcp-servers"] = {
            str(name): _serialize_copilot_mcp_server(meta.mcp_servers[name])
            for name in sorted(meta.mcp_servers, key=str)
        }


def _build_copilot_frontmatter(
    spec: AgentTemplate,
    meta: CopilotTargetConfig,
    tools: tuple[str, ...],
) -> dict[str, object]:
    fm: dict[str, object] = {
        "name": str(spec.slug),
        "description": meta.description_override or spec.description,
    }
    if tools:
        fm["tools"] = list(tools)
    if meta.target is not None:
        fm["target"] = meta.target
    if meta.model is not None:
        fm["model"] = meta.model
    fm["disable-model-invocation"] = meta.disable_model_invocation
    fm["user-invocable"] = meta.user_invocable
    _append_copilot_extras(fm, meta)
    return fm


class CopilotEmitter:
    """ArtifactEmitter targeting GitHub Copilot `.agent.md` files."""

    @property
    def target(self) -> AgentTargetId:
        return HarnessId.COPILOT

    @property
    def harness(self) -> str:
        return HarnessId.COPILOT.value

    @property
    def surface(self) -> str:
        return "agents"

    def extract_meta(self, spec: AgentTemplate) -> CopilotTargetConfig:
        return (
            spec.overrides.copilot if spec.overrides.copilot is not None else CopilotTargetConfig()
        )

    def compile_agent(
        self,
        spec: AgentTemplate,
        meta: CopilotTargetConfig,
        *,
        templates: TemplatePort,
        trust: OperatorTrustContext,
        bundle_name: KebabSlug | None = None,
        bundle_sha256: Sha256Hex | None = None,
    ) -> TargetCompileOutput:
        _ = (bundle_name, bundle_sha256)
        validate_copilot_stdio_mcp_trust(meta, trust=trust)
        slug = str(spec.slug)
        tools = project_capabilities(spec.capabilities, HarnessId.COPILOT)
        body = render_role_body(spec, HarnessId.COPILOT, tools, templates=templates)
        body_chars = len(body.strip("\n"))
        if body_chars > meta.max_body_chars:
            raise DomainError(
                "Copilot rendered agent body exceeds maximum character limit",
                exit_code=ExitCode.POLICY,
                reason_code=ReasonCode.POLICY_VIOLATION,
            )

        fm = _build_copilot_frontmatter(spec, meta, tools)
        rel_path = (
            str(meta.output_path)
            if meta.output_path is not None
            else f"com.github.copilot/agents/{slug}.agent.md"
        )
        artifact = make_compiled_artifact(
            rel_path=rel_path,
            text=dump_yaml_frontmatter(fm, body),
            target=HarnessId.COPILOT,
            agent=slug,
        )
        return TargetCompileOutput(artifacts=(artifact,))

    def emit(
        self,
        spec: AgentTemplate,
        meta: CopilotTargetConfig,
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


__all__ = ["CopilotEmitter"]
