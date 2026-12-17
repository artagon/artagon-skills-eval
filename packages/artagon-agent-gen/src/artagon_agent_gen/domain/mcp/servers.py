"""Unified McpServerSpec discriminated union, McpToolFilter, and harness filter projection."""

from __future__ import annotations

import fnmatch
from typing import Annotated, Literal, Self

from pydantic import BeforeValidator, Field, StrictBool, StrictInt, model_validator

from artagon_agent_gen.domain.base import FrozenBase, _reject_bool
from artagon_agent_gen.domain.collections import PersistentMap, pmap_empty
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.capabilities import JsonMcpCaps
from artagon_agent_gen.domain.harnesses.profile import HarnessProfile
from artagon_agent_gen.domain.primitives import (
    EnvVarName,
    LoopbackOrHttpsUrl,
    McpArgStr,
    McpCommandStr,
    McpHeaderName,
    McpToolPattern,
    SafeRelPath,
    SingleLineDescription,
)
from artagon_agent_gen.domain.security.secrets import McpSecretOrRef

type TimeoutSec = Annotated[StrictInt, BeforeValidator(_reject_bool), Field(ge=1, le=3600)]
type TimeoutMs = Annotated[StrictInt, BeforeValidator(_reject_bool), Field(ge=1, le=3_600_000)]


class McpTimeouts(FrozenBase):
    """Optional startup, tool, and request timeouts across MCP transports."""

    startup_timeout_sec: TimeoutSec | None = None
    tool_timeout_sec: TimeoutSec | None = None
    startup_timeout_ms: TimeoutMs | None = Field(default=None, alias="startupTimeoutMs")
    tool_timeout_ms: TimeoutMs | None = Field(default=None, alias="toolTimeoutMs")
    request_timeout_ms: TimeoutMs | None = Field(default=None, alias="requestTimeoutMs")


class McpToolFilter(FrozenBase):
    """Canonical MCP tool filter supporting Codex allowlist + narrower denylist."""

    enabled_tools: tuple[McpToolPattern, ...] | None = None
    disabled_tools: tuple[McpToolPattern, ...] = ()

    @model_validator(mode="after")
    def _reject_contradictory_exact_overlap(self) -> McpToolFilter:
        if self.enabled_tools is not None and (set(self.enabled_tools) & set(self.disabled_tools)):
            raise ValueError("Tool cannot appear in both enabled_tools and disabled_tools")
        return self


def _filter_projection_would_widen(
    enabled: tuple[McpToolPattern, ...],
    disabled: tuple[McpToolPattern, ...],
) -> bool:
    if any("*" in str(pat) for pat in enabled):
        return True
    for tool in enabled:
        tool_name = str(tool)
        if any(fnmatch.fnmatchcase(tool_name, str(deny_pat)) for deny_pat in disabled):
            return True
    return False


def project_tool_filter_for_harness(
    tool_filter: McpToolFilter,
    profile: HarnessProfile,
) -> McpToolFilter:
    """Project McpToolFilter onto a target harness, failing closed on lossy widening."""
    requires_exclusive = (
        isinstance(profile.mcp, JsonMcpCaps) and profile.mcp.mutually_exclusive_tool_filters
    )
    if not requires_exclusive:
        return tool_filter
    if tool_filter.enabled_tools is None or not tool_filter.disabled_tools:
        return tool_filter
    if not tool_filter.enabled_tools:
        return McpToolFilter(enabled_tools=(), disabled_tools=())
    if _filter_projection_would_widen(tool_filter.enabled_tools, tool_filter.disabled_tools):
        raise DomainError(
            "Target harness requires mutually exclusive tool filters; dropping disabled_tools "
            "would widen access",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.LOSSY_TOOL_FILTER,
        )
    return McpToolFilter(enabled_tools=tool_filter.enabled_tools, disabled_tools=())


def _empty_header_map() -> PersistentMap[McpHeaderName, McpSecretOrRef]:
    return pmap_empty()


def _empty_env_map() -> PersistentMap[EnvVarName, McpSecretOrRef]:
    return pmap_empty()


class _RemoteMcpBase(FrozenBase):
    """Shared validated base for BOTH Streamable HTTP and SSE transports."""

    url: LoopbackOrHttpsUrl
    headers: PersistentMap[McpHeaderName, McpSecretOrRef] = Field(default_factory=_empty_header_map)
    bearer_token_env_var: EnvVarName | None = Field(default=None, alias="bearerTokenEnvVar")
    timeouts: McpTimeouts = Field(default_factory=McpTimeouts)
    tool_filter: McpToolFilter = Field(default_factory=McpToolFilter)
    enabled: StrictBool = True
    description: SingleLineDescription | None = None

    @model_validator(mode="after")
    def _validate_remote_auth_and_headers(self) -> Self:
        folded = [str(key).casefold() for key in self.headers]
        if len(folded) != len(set(folded)):
            raise ValueError("Duplicate HTTP header names differing only by case")
        if self.bearer_token_env_var is not None and "authorization" in folded:
            raise ValueError("Cannot specify both bearer_token_env_var and Authorization header")
        return self


class StdioMcpServer(FrozenBase):
    """Local stdio MCP server specification (zero default on transport tag)."""

    transport: Literal["stdio"]
    command: McpCommandStr
    args: tuple[McpArgStr, ...] = ()
    env: PersistentMap[EnvVarName, McpSecretOrRef] = Field(default_factory=_empty_env_map)
    cwd: SafeRelPath | None = None
    timeouts: McpTimeouts = Field(default_factory=McpTimeouts)
    tool_filter: McpToolFilter = Field(default_factory=McpToolFilter)
    enabled: StrictBool = True
    description: SingleLineDescription | None = None


class StreamableHttpMcpServer(_RemoteMcpBase):
    """Streamable HTTP MCP server specification (zero default on transport tag)."""

    transport: Literal["http"]
    auth_provider: Literal["oauth", "google_credentials", "none"] | None = None


class SseMcpServer(_RemoteMcpBase):
    """Legacy SSE MCP server specification sharing _RemoteMcpBase auth/header validation."""

    transport: Literal["sse"]


type McpServerSpec = Annotated[
    StdioMcpServer | StreamableHttpMcpServer | SseMcpServer,
    Field(discriminator="transport"),
]

__all__ = [
    "McpServerSpec",
    "McpTimeouts",
    "McpToolFilter",
    "SseMcpServer",
    "StdioMcpServer",
    "StreamableHttpMcpServer",
    "TimeoutMs",
    "TimeoutSec",
    "project_tool_filter_for_harness",
]
