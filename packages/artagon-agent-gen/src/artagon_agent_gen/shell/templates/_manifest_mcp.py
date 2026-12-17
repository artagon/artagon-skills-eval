"""MCP server serialization helpers for plugin and Gemini extension manifests."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal, assert_never

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.harnesses.registry import HARNESS_REGISTRY
from artagon_agent_gen.domain.mcp.servers import (
    McpServerSpec,
    McpToolFilter,
    SseMcpServer,
    StdioMcpServer,
    StreamableHttpMcpServer,
    project_tool_filter_for_harness,
)
from artagon_agent_gen.domain.primitives import McpServerKey
from artagon_agent_gen.shell.hooks._wire import format_secret_dict


def _headers_with_bearer(server: StreamableHttpMcpServer | SseMcpServer) -> dict[str, str]:
    headers = format_secret_dict(server.headers)
    if server.bearer_token_env_var is not None:
        headers["Authorization"] = f"Bearer ${{{server.bearer_token_env_var}}}"
    return headers


def _attach_gemini_or_kimi_filter(
    entry: dict[str, object],
    tool_filter: McpToolFilter,
    *,
    allow_key: str,
    deny_key: str,
) -> None:
    if tool_filter.enabled_tools is not None:
        entry[allow_key] = [str(t) for t in tool_filter.enabled_tools]
    if tool_filter.disabled_tools:
        entry[deny_key] = [str(t) for t in tool_filter.disabled_tools]


def _attach_antigravity_filter(entry: dict[str, object], tool_filter: McpToolFilter) -> None:
    projected = project_tool_filter_for_harness(
        tool_filter,
        HARNESS_REGISTRY[HarnessId.ANTIGRAVITY],
    )
    if projected.enabled_tools is not None:
        entry["enabled_tools"] = [str(t) for t in projected.enabled_tools]
    elif projected.disabled_tools:
        entry["disabled_tools"] = [str(t) for t in projected.disabled_tools]


def _attach_copilot_filter(entry: dict[str, object], tool_filter: McpToolFilter) -> None:
    if (
        tool_filter.disabled_tools
        or tool_filter.enabled_tools is None
        or not tool_filter.enabled_tools
    ):
        raise DomainError(
            "Copilot manifest mcpServers cannot express disabled_tools or an empty allowlist "
            "without widening access",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.LOSSY_TOOL_FILTER,
        )
    entry["tools"] = [str(t) for t in tool_filter.enabled_tools]


def _attach_manifest_tool_filter(
    entry: dict[str, object],
    tool_filter: McpToolFilter,
    *,
    harness: HarnessId,
) -> None:
    if tool_filter.enabled_tools is None and not tool_filter.disabled_tools:
        return
    if harness is HarnessId.GEMINI:
        _attach_gemini_or_kimi_filter(
            entry,
            tool_filter,
            allow_key="includeTools",
            deny_key="excludeTools",
        )
        return
    if harness is HarnessId.KIMI:
        _attach_gemini_or_kimi_filter(
            entry,
            tool_filter,
            allow_key="enabledTools",
            deny_key="disabledTools",
        )
        return
    if harness is HarnessId.ANTIGRAVITY:
        _attach_antigravity_filter(entry, tool_filter)
        return
    if harness is HarnessId.COPILOT:
        _attach_copilot_filter(entry, tool_filter)
        return
    raise DomainError(
        f"Manifest mcpServers for {harness.value} cannot serialize tool_filter without "
        "widening access",
        exit_code=ExitCode.POLICY,
        reason_code=ReasonCode.LOSSY_TOOL_FILTER,
    )


def _translate_stdio_server(
    server: StdioMcpServer,
    *,
    include_stdio_type: bool,
) -> dict[str, object]:
    entry: dict[str, object] = (
        {"type": "stdio", "command": str(server.command)}
        if include_stdio_type
        else {"command": str(server.command)}
    )
    if server.args:
        entry["args"] = [str(a) for a in server.args]
    if server.env:
        entry["env"] = format_secret_dict(server.env)
    if server.cwd is not None:
        entry["cwd"] = str(server.cwd)
    return entry


def _translate_remote_server(
    server: StreamableHttpMcpServer | SseMcpServer,
    *,
    remote_url_key: Literal["url", "serverUrl", "httpUrl"],
    include_stdio_type: bool,
) -> dict[str, object]:
    url_key = (
        "url"
        if (remote_url_key == "httpUrl" and isinstance(server, SseMcpServer))
        else remote_url_key
    )
    entry: dict[str, object] = (
        {"type": server.transport, url_key: server.url}
        if include_stdio_type
        else {url_key: server.url}
    )
    headers = _headers_with_bearer(server)
    if headers:
        entry["headers"] = headers
    return entry


def _translate_manifest_mcp_server(
    server: McpServerSpec,
    *,
    harness: HarnessId,
    remote_url_key: Literal["url", "serverUrl", "httpUrl"],
    include_stdio_type: bool,
) -> dict[str, object]:
    match server:
        case StdioMcpServer():
            entry = _translate_stdio_server(server, include_stdio_type=include_stdio_type)
        case StreamableHttpMcpServer() | SseMcpServer():
            entry = _translate_remote_server(
                server,
                remote_url_key=remote_url_key,
                include_stdio_type=include_stdio_type,
            )
        case _:
            assert_never(server)
    _attach_manifest_tool_filter(entry, server.tool_filter, harness=harness)
    return entry


def translate_manifest_mcp_map(
    servers: Mapping[McpServerKey, McpServerSpec],
    *,
    harness: HarnessId,
    remote_url_key: Literal["url", "serverUrl", "httpUrl"],
    include_stdio_type: bool,
) -> dict[str, dict[str, object]]:
    """Serialize enabled PluginManifestSpec.mcp_servers with target-specific keys and filters."""
    return {
        str(name): _translate_manifest_mcp_server(
            servers[name],
            harness=harness,
            remote_url_key=remote_url_key,
            include_stdio_type=include_stdio_type,
        )
        for name in sorted(servers, key=str)
        if servers[name].enabled
    }


__all__ = ["translate_manifest_mcp_map"]
