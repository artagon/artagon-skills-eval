"""JSON MCP wire dialect data and the single server-entry translator shared by all JSON emitters."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, assert_never

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.capabilities import JsonMcpCaps
from artagon_agent_gen.domain.harnesses.profile import HarnessProfile
from artagon_agent_gen.domain.mcp.permissions import ResolvedMcpPermissions
from artagon_agent_gen.domain.mcp.servers import (
    McpServerSpec,
    SseMcpServer,
    StdioMcpServer,
    StreamableHttpMcpServer,
    project_tool_filter_for_harness,
)
from artagon_agent_gen.domain.security.redaction import redact_args, redact_url
from artagon_agent_gen.shell.mcp._shared import headers_with_bearer_translation, resolve_env_map

type JsonEntryHook = Callable[[dict[str, object], McpServerSpec, HarnessProfile], None]
type PermissionSnippetHook = Callable[[ResolvedMcpPermissions], str]
type RemoteMcpServer = StreamableHttpMcpServer | SseMcpServer


@dataclass(frozen=True, slots=True, kw_only=True)
class JsonMcpDialect:
    """Per-harness JSON wire differences that `HarnessProfile.mcp` does not carry."""

    stdio_type: str | None = None
    remote_type: Literal["transport", "remote"] | None = None
    command_as_list: bool = False
    env_key: str = "env"
    emit_cwd: bool = True
    sse_url_key: str | None = None
    raw_bearer_key: str | None = None
    lenient_transports: bool = False
    redacted_preview: bool = False
    yields_shared_project_file: bool = False
    extras: JsonEntryHook | None = None
    permission_snippet: PermissionSnippetHook | None = None


DEFAULT_JSON_MCP_DIALECT = JsonMcpDialect()


def resolve_tool_timeout_ms(server: McpServerSpec) -> int | None:
    """Resolve the effective per-tool timeout in milliseconds (tool ms > request ms > tool sec)."""
    if server.timeouts.tool_timeout_ms is not None:
        return server.timeouts.tool_timeout_ms
    if (
        isinstance(server, (StreamableHttpMcpServer, SseMcpServer))
        and server.timeouts.request_timeout_ms is not None
    ):
        return server.timeouts.request_timeout_ms
    if server.timeouts.tool_timeout_sec is not None:
        return server.timeouts.tool_timeout_sec * 1000
    return None


def attach_enabled_flag(entry: dict[str, object], server: McpServerSpec) -> None:
    """Emit `enabled` when a server is disabled or the flag was set explicitly."""
    if not server.enabled or "enabled" in server.model_fields_set:
        entry["enabled"] = server.enabled


def attach_projected_tool_filter(
    entry: dict[str, object], server: McpServerSpec, profile: HarnessProfile
) -> None:
    """Emit mutually exclusive `enabled_tools`/`disabled_tools` projected for the harness."""
    projected = project_tool_filter_for_harness(server.tool_filter, profile)
    if projected.enabled_tools is not None:
        entry["enabled_tools"] = [str(t) for t in projected.enabled_tools]
    elif projected.disabled_tools:
        entry["disabled_tools"] = [str(t) for t in projected.disabled_tools]


def attach_timeout_and_tool_lists(
    entry: dict[str, object], server: McpServerSpec, profile: HarnessProfile
) -> None:
    """Emit Gemini-family `timeout`, `includeTools`, and `excludeTools` keys."""
    _ = profile
    timeout_ms = resolve_tool_timeout_ms(server)
    if timeout_ms is not None:
        entry["timeout"] = timeout_ms
    if server.tool_filter.enabled_tools is not None:
        entry["includeTools"] = [str(t) for t in server.tool_filter.enabled_tools]
    if server.tool_filter.disabled_tools:
        entry["excludeTools"] = [str(t) for t in server.tool_filter.disabled_tools]


def _render_args(server: StdioMcpServer, *, redact: bool) -> list[str]:
    raw_args = tuple(str(a) for a in server.args)
    return list(redact_args(raw_args) if redact else raw_args)


def _stdio_entry(
    server: StdioMcpServer, dialect: JsonMcpDialect, *, redact: bool
) -> dict[str, object]:
    entry: dict[str, object] = {}
    if dialect.stdio_type is not None:
        entry["type"] = dialect.stdio_type
    args = _render_args(server, redact=redact)
    if dialect.command_as_list:
        entry["command"] = [str(server.command), *args]
    else:
        entry["command"] = str(server.command)
        if args:
            entry["args"] = args
    if server.env:
        entry[dialect.env_key] = resolve_env_map(server.env, redact=redact)
    if dialect.emit_cwd and server.cwd is not None:
        entry["cwd"] = str(server.cwd)
    return entry


def _attach_remote_auth(
    entry: dict[str, object], server: RemoteMcpServer, dialect: JsonMcpDialect, *, redact: bool
) -> None:
    if dialect.raw_bearer_key is None:
        headers = headers_with_bearer_translation(server, redact=redact)
        if headers:
            entry["headers"] = headers
        return
    if isinstance(server, SseMcpServer):
        entry["transport"] = "sse"
    if server.headers:
        entry["headers"] = resolve_env_map(server.headers, redact=redact)
    if server.bearer_token_env_var is not None:
        entry[dialect.raw_bearer_key] = str(server.bearer_token_env_var)


def _remote_entry(
    server: RemoteMcpServer, dialect: JsonMcpDialect, url_key: str, *, redact: bool
) -> dict[str, object]:
    entry: dict[str, object] = {}
    if dialect.remote_type == "transport":
        entry["type"] = server.transport
    elif dialect.remote_type == "remote":
        entry["type"] = "remote"
    key = url_key
    if dialect.sse_url_key is not None and isinstance(server, SseMcpServer):
        key = dialect.sse_url_key
    entry[key] = redact_url(server.url) if redact else server.url
    _attach_remote_auth(entry, server, dialect, redact=redact)
    return entry


def translate_json_server(
    server: McpServerSpec,
    *,
    profile: HarnessProfile,
    caps: JsonMcpCaps,
    dialect: JsonMcpDialect,
    redact: bool = False,
) -> dict[str, object]:
    """Translate one McpServerSpec into the harness JSON entry described by caps and dialect."""
    if not dialect.lenient_transports and server.transport not in caps.transports:
        raise DomainError(
            f"{profile.display_name} does not support MCP transport '{server.transport}'",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )
    match server:
        case StdioMcpServer():
            entry = _stdio_entry(server, dialect, redact=redact)
        case StreamableHttpMcpServer() | SseMcpServer():
            entry = _remote_entry(server, dialect, caps.remote_url_key, redact=redact)
        case _:
            assert_never(server)
    if dialect.extras is not None:
        dialect.extras(entry, server, profile)
    return entry


__all__ = [
    "DEFAULT_JSON_MCP_DIALECT",
    "JsonEntryHook",
    "JsonMcpDialect",
    "PermissionSnippetHook",
    "attach_enabled_flag",
    "attach_projected_tool_filter",
    "attach_timeout_and_tool_lists",
    "resolve_tool_timeout_ms",
    "translate_json_server",
]
