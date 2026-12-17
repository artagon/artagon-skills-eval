"""Cursor MCP ConfigMergeEmitter merging `mcpServers` into `.cursor/mcp.json`."""

from __future__ import annotations

from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.shell.mcp._json_emitter import DataDrivenJsonMcpEmitter


class CursorMcpEmitter(DataDrivenJsonMcpEmitter):
    """Cursor ConfigMergeEmitter merging `mcpServers` into `.cursor/mcp.json`."""

    def __init__(self) -> None:
        super().__init__(HarnessId.CURSOR)


__all__ = ["CursorMcpEmitter"]
