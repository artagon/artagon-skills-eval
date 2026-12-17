"""Antigravity IDE MCP ConfigMergeEmitter sharing mcp_config.json with strict SSE rejection."""

from __future__ import annotations

import json

from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.mcp.permissions import ResolvedMcpPermissions
from artagon_agent_gen.shell.mcp._json_dialect import JsonMcpDialect, attach_projected_tool_filter
from artagon_agent_gen.shell.mcp._json_emitter import DataDrivenJsonMcpEmitter
from artagon_agent_gen.shell.mcp.agy import render_agy_permission_snippet_data


def render_antigravity_ide_permission_snippet(resolved: ResolvedMcpPermissions) -> str:
    """Render Antigravity IDE mutually exclusive tool-filter snippet text."""
    header = (
        "# === Antigravity IDE (MCP server tool filter — "
        "enabled_tools and disabled_tools are mutually exclusive) ==="
    )
    body = json.dumps(render_agy_permission_snippet_data(resolved), indent=2, sort_keys=False)
    return f"{header}\n{body}\n"


_ANTIGRAVITY_IDE_DIALECT = JsonMcpDialect(
    extras=attach_projected_tool_filter,
    permission_snippet=render_antigravity_ide_permission_snippet,
)


class AntigravityIdeMcpEmitter(DataDrivenJsonMcpEmitter):
    """Antigravity IDE ConfigMergeEmitter sharing mcp_config.json with strict SSE rejection."""

    def __init__(self) -> None:
        super().__init__(HarnessId.ANTIGRAVITY_IDE, _ANTIGRAVITY_IDE_DIALECT)


__all__ = [
    "AntigravityIdeMcpEmitter",
    "render_antigravity_ide_permission_snippet",
]
