"""CAO v2.5.4 frontmatter, allowedTools, and unified MCP serialization helpers."""

from __future__ import annotations

from typing import assert_never

from artagon_agent_gen.domain.agents.capabilities import project_capabilities
from artagon_agent_gen.domain.agents.policies import (
    derive_cao_permission_mode,
    derive_codex_sandbox_mode,
)
from artagon_agent_gen.domain.agents.spec import AgentTemplate
from artagon_agent_gen.domain.agents.targets.cao import CaoProfileConfig
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.mcp.servers import (
    McpServerSpec,
    SseMcpServer,
    StdioMcpServer,
    StreamableHttpMcpServer,
)
from artagon_agent_gen.shell.targets._shared import dedupe_preserve_order, format_secret_map


def serialize_cao_mcp_server(srv: McpServerSpec) -> dict[str, object]:
    """Serialize one unified McpServerSpec into CAO v2.5.4 frontmatter shape."""
    match srv:
        case StdioMcpServer():
            out: dict[str, object] = {"type": "stdio", "command": str(srv.command)}
            if srv.args:
                out["args"] = [str(arg) for arg in srv.args]
            if srv.env:
                out["env"] = format_secret_map(srv.env)
            timeout = srv.timeouts.tool_timeout_sec or srv.timeouts.startup_timeout_sec
            if timeout is not None:
                out["timeout"] = timeout
            return out
        case StreamableHttpMcpServer() | SseMcpServer():
            out = {"type": srv.transport, "url": srv.url}
            headers = format_secret_map(srv.headers)
            if srv.bearer_token_env_var is not None:
                headers["Authorization"] = f"Bearer ${{{srv.bearer_token_env_var}}}"
            if headers:
                out["headers"] = headers
            return out
    assert_never(srv)


def derive_cao_allowed_tools(spec: AgentTemplate, meta: CaoProfileConfig) -> list[str]:
    """Project capabilities + extras + implicit @server references for CAO allowedTools."""
    projected = list(project_capabilities(spec.capabilities, HarnessId.CAO))
    combined = dedupe_preserve_order([*projected, *meta.allowed_tools_extra])
    if combined and meta.mcp_servers:
        for raw_name in sorted(meta.mcp_servers, key=str):
            srv_name = str(raw_name)
            has_ref = any(
                token == f"@{srv_name}" or token.startswith(f"@{srv_name}/") for token in combined
            )
            if not has_ref:
                combined.append(f"@{srv_name}")
    return combined


def _set_optional_pairs(
    target: dict[str, object],
    pairs: tuple[tuple[str, object | None], ...],
) -> None:
    for key, val in pairs:
        if val is not None:
            target[key] = val


def _build_codex_cfg(spec: AgentTemplate, meta: CaoProfileConfig) -> dict[str, object] | None:
    codex_cfg: dict[str, object] = {k: meta.codex_config[k] for k in sorted(meta.codex_config)}
    if meta.provider == "codex" and "sandbox_mode" not in codex_cfg:
        codex_cfg["sandbox_mode"] = derive_codex_sandbox_mode(spec.policy)
    return codex_cfg or None


def _build_container_cfg(meta: CaoProfileConfig) -> dict[str, object] | None:
    if meta.container is None:
        return None
    return {"path_maps": [{"host": m.host, "guest": m.guest} for m in meta.container.path_maps]}


def _build_kiro_cfg(meta: CaoProfileConfig) -> dict[str, object] | None:
    if meta.kiro_config is None or meta.kiro_config.effort is None:
        return None
    return {"effort": meta.kiro_config.effort}


def _append_provider_specific_fields(
    fm: dict[str, object],
    spec: AgentTemplate,
    meta: CaoProfileConfig,
) -> None:
    claude_cfg = (
        meta.claude_config.model_dump(mode="python", exclude_none=True)
        if meta.claude_config is not None
        else {}
    )
    _set_optional_pairs(
        fm,
        (
            ("claudeConfig", claude_cfg or None),
            ("native_agent", meta.native_agent),
            ("codexProfile", meta.codex_profile),
            ("codexConfig", _build_codex_cfg(spec, meta)),
            ("engine", meta.engine),
            ("kiroConfig", _build_kiro_cfg(meta)),
            ("kimiSwarm", meta.kimi_swarm),
            ("kimiSwarmMaxConcurrency", meta.kimi_swarm_max_concurrency),
            ("hermesProfile", meta.hermes_profile),
            ("grokNativeWorkflows", meta.grok_native_workflows),
            ("provider_init_timeout", meta.provider_init_timeout),
            ("container", _build_container_cfg(meta)),
        ),
    )


def _cao_skills_and_mcp(
    spec: AgentTemplate,
    meta: CaoProfileConfig,
) -> tuple[list[str] | None, dict[str, dict[str, object]] | None]:
    skills_val: list[str] | None = None
    if meta.skills is not None:
        skills_val = [str(s) for s in meta.skills]
    elif spec.skills:
        skills_val = [str(s) for s in spec.skills]
    mcp_val = (
        {
            str(name): serialize_cao_mcp_server(meta.mcp_servers[name])
            for name in sorted(meta.mcp_servers, key=str)
        }
        if meta.mcp_servers
        else None
    )
    return skills_val, mcp_val


def build_cao_frontmatter(
    spec: AgentTemplate,
    meta: CaoProfileConfig,
    profile_name: str,
    allowed_tools: list[str],
) -> dict[str, object]:
    """Assemble exact v2.5.4 CAO YAML frontmatter key order."""
    fm: dict[str, object] = {
        "name": profile_name,
        "description": meta.description_override or spec.description,
        "provider": meta.provider,
        "role": meta.role,
    }
    skills_val, mcp_val = _cao_skills_and_mcp(spec, meta)
    _set_optional_pairs(
        fm,
        (
            ("model", meta.model),
            ("permissionMode", meta.permission_mode or derive_cao_permission_mode(spec.policy)),
            ("allowedTools", allowed_tools or None),
            (
                "delegateTools",
                list(meta.delegate_tools) if meta.delegate_tools is not None else None,
            ),
            ("skills", skills_val),
            ("capabilities", list(meta.capabilities) if meta.capabilities else None),
            ("tags", list(meta.tags) if meta.tags else None),
            ("mcpServers", mcp_val),
        ),
    )
    _append_provider_specific_fields(fm, spec, meta)
    return fm


__all__ = [
    "build_cao_frontmatter",
    "derive_cao_allowed_tools",
    "serialize_cao_mcp_server",
]
