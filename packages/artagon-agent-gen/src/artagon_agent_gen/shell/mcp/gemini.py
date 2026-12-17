"""Gemini CLI MCP ConfigMergeEmitter merging `mcpServers` into `.gemini/settings.json`."""

from __future__ import annotations

from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.shell.mcp._json_dialect import JsonMcpDialect, attach_timeout_and_tool_lists
from artagon_agent_gen.shell.mcp._json_emitter import DataDrivenJsonMcpEmitter

GEMINI_FAMILY_DIALECT = JsonMcpDialect(sse_url_key="url", extras=attach_timeout_and_tool_lists)


class GeminiMcpEmitter(DataDrivenJsonMcpEmitter):
    """Gemini CLI ConfigMergeEmitter merging `mcpServers` into `.gemini/settings.json`."""

    def __init__(self) -> None:
        super().__init__(HarnessId.GEMINI, GEMINI_FAMILY_DIALECT)


__all__ = ["GEMINI_FAMILY_DIALECT", "GeminiMcpEmitter"]
