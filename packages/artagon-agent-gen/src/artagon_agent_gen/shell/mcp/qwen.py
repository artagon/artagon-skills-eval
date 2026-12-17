"""Qwen Code MCP ConfigMergeEmitter merging `mcpServers` into `.qwen/settings.json`."""

from __future__ import annotations

from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.shell.mcp._json_emitter import DataDrivenJsonMcpEmitter
from artagon_agent_gen.shell.mcp.gemini import GEMINI_FAMILY_DIALECT


class QwenMcpEmitter(DataDrivenJsonMcpEmitter):
    """Qwen Code ConfigMergeEmitter merging `mcpServers` into `.qwen/settings.json`."""

    def __init__(self) -> None:
        super().__init__(HarnessId.QWEN, GEMINI_FAMILY_DIALECT)


__all__ = ["QwenMcpEmitter"]
