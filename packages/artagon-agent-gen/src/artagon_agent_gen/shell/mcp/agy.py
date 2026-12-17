"""Antigravity (agy) MCP ConfigMergeEmitter honoring VersionPin wire compat and tool filters."""

from __future__ import annotations

import json

from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.mcp.permissions import ResolvedMcpPermissions
from artagon_agent_gen.shell.mcp._json_dialect import JsonMcpDialect, attach_projected_tool_filter
from artagon_agent_gen.shell.mcp._json_emitter import DataDrivenJsonMcpEmitter


def render_agy_permission_snippet_data(
    resolved: ResolvedMcpPermissions,
) -> dict[str, dict[str, dict[str, list[str]]]]:
    """Build mutually exclusive Antigravity disabled_tools/enabled_tools JSON map."""
    servers_out: dict[str, dict[str, list[str]]] = {}
    for srv in sorted(resolved.servers):
        entry = resolved.servers[srv]
        concrete_denies = sorted({t for t in entry.deny if t != "*"})
        if concrete_denies:
            servers_out[srv] = {"disabled_tools": concrete_denies}
        elif entry.allow:
            servers_out[srv] = {"enabled_tools": sorted(set(entry.allow))}
        else:
            servers_out[srv] = {}
    return {"mcpServers": servers_out}


def render_agy_permission_snippet(resolved: ResolvedMcpPermissions) -> str:
    """Render Antigravity SDK/MCP mutually exclusive tool-filter snippet text."""
    header = (
        "# === Antigravity CLI (SDK/MCP server tool filter — "
        "enabled_tools and disabled_tools are mutually exclusive) ==="
    )
    body = json.dumps(render_agy_permission_snippet_data(resolved), indent=2, sort_keys=False)
    return f"{header}\n{body}\n"


_AGY_DIALECT = JsonMcpDialect(
    lenient_transports=True,
    extras=attach_projected_tool_filter,
    permission_snippet=render_agy_permission_snippet,
)


class AntigravityMcpEmitter(DataDrivenJsonMcpEmitter):
    """Antigravity CLI (agy) ConfigMergeEmitter pinned to VersionPin.mcp_wire_compat."""

    def __init__(self) -> None:
        super().__init__(HarnessId.ANTIGRAVITY, _AGY_DIALECT)


__all__ = [
    "AntigravityMcpEmitter",
    "render_agy_permission_snippet",
    "render_agy_permission_snippet_data",
]
