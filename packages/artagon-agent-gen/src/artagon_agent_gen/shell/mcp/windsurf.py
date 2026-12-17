"""Windsurf MCP ConfigMergeEmitter (user scope only; 100-tool cap from the harness profile)."""

from __future__ import annotations

from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.harnesses.profile import HarnessProfile
from artagon_agent_gen.domain.mcp.servers import McpServerSpec
from artagon_agent_gen.shell.mcp._json_dialect import JsonMcpDialect
from artagon_agent_gen.shell.mcp._json_emitter import DataDrivenJsonMcpEmitter


def _attach_windsurf_disabled_tools(
    entry: dict[str, object], server: McpServerSpec, profile: HarnessProfile
) -> None:
    _ = profile
    if server.tool_filter.disabled_tools:
        entry["disabledTools"] = [str(t) for t in server.tool_filter.disabled_tools]


_WINDSURF_DIALECT = JsonMcpDialect(extras=_attach_windsurf_disabled_tools)


class WindsurfMcpEmitter(DataDrivenJsonMcpEmitter):
    """Windsurf ConfigMergeEmitter for user-scope `.codeium/windsurf/mcp_config.json`."""

    def __init__(self) -> None:
        super().__init__(HarnessId.WINDSURF, _WINDSURF_DIALECT)


__all__ = ["WindsurfMcpEmitter"]
