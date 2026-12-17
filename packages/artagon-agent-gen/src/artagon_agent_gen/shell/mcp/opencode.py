"""OpenCode MCP ConfigMergeEmitter for `opencode.json` (`mcp`), refusing `.jsonc` [OPUS-15]."""

from __future__ import annotations

from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.harnesses.profile import HarnessProfile
from artagon_agent_gen.domain.mcp.servers import McpServerSpec
from artagon_agent_gen.domain.primitives import SafeRelPath
from artagon_agent_gen.shell.mcp._json_dialect import (
    JsonMcpDialect,
    attach_enabled_flag,
    resolve_tool_timeout_ms,
)
from artagon_agent_gen.shell.mcp._json_emitter import DataDrivenJsonMcpEmitter


def _attach_opencode_common(
    entry: dict[str, object], server: McpServerSpec, profile: HarnessProfile
) -> None:
    _ = profile
    attach_enabled_flag(entry, server)
    timeout_ms = resolve_tool_timeout_ms(server)
    if timeout_ms is not None:
        entry["timeout"] = timeout_ms


_OPENCODE_DIALECT = JsonMcpDialect(
    stdio_type="local",
    remote_type="remote",
    command_as_list=True,
    env_key="environment",
    emit_cwd=False,
    redacted_preview=True,
    extras=_attach_opencode_common,
)


class OpenCodeMcpEmitter(DataDrivenJsonMcpEmitter):
    """OpenCode ConfigMergeEmitter for `opencode.json` (`mcp`), refusing `.jsonc` [OPUS-15]."""

    def __init__(self, *, target_rel_path: SafeRelPath | None = None) -> None:
        super().__init__(HarnessId.OPENCODE, _OPENCODE_DIALECT, target_rel_path=target_rel_path)


__all__ = ["OpenCodeMcpEmitter"]
