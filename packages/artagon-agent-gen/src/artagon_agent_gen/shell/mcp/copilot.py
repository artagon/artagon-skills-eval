"""GitHub Copilot CLI MCP ConfigMergeEmitter (.copilot/mcp-config.json / .mcp.json)."""

from __future__ import annotations

from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.harnesses.profile import HarnessProfile
from artagon_agent_gen.domain.mcp.permissions import ResolvedMcpPermissions
from artagon_agent_gen.domain.mcp.servers import McpServerSpec
from artagon_agent_gen.shell.mcp._json_dialect import JsonMcpDialect
from artagon_agent_gen.shell.mcp._json_emitter import DataDrivenJsonMcpEmitter


def _attach_copilot_extras(
    entry: dict[str, object], server: McpServerSpec, profile: HarnessProfile
) -> None:
    _ = profile
    if server.tool_filter.enabled_tools is not None and server.tool_filter.enabled_tools:
        entry["tools"] = [str(t) for t in server.tool_filter.enabled_tools]
    if server.timeouts.tool_timeout_sec is not None:
        entry["timeout"] = server.timeouts.tool_timeout_sec


def render_copilot_permission_snippet(resolved: ResolvedMcpPermissions) -> str:
    """Render GitHub Copilot CLI `--deny-tool` / `--allow-tool` launch flags."""
    header = "# === GitHub Copilot CLI (session launch flags — deny beats allow) ==="
    flags: list[str] = []
    for srv in sorted(resolved.servers):
        for tool in resolved.servers[srv].deny:
            flags.append(f"--deny-tool='{srv}'" if tool == "*" else f"--deny-tool='{srv}({tool})'")
    for srv in sorted(resolved.servers):
        for tool in resolved.servers[srv].allow:
            flags.append(
                f"--allow-tool='{srv}'" if tool == "*" else f"--allow-tool='{srv}({tool})'"
            )
    if not flags:
        return f"{header}\n# (no Copilot --allow-tool / --deny-tool flags resolved)\n"
    return header + "\ncopilot \\\n  " + " \\\n  ".join(flags) + "\n"


_COPILOT_DIALECT = JsonMcpDialect(
    stdio_type="stdio",
    remote_type="transport",
    emit_cwd=False,
    yields_shared_project_file=True,
    extras=_attach_copilot_extras,
    permission_snippet=render_copilot_permission_snippet,
)


class CopilotMcpEmitter(DataDrivenJsonMcpEmitter):
    """GitHub Copilot CLI ConfigMergeEmitter yielding to Claude on shared project `.mcp.json`."""

    def __init__(self) -> None:
        super().__init__(HarnessId.COPILOT, _COPILOT_DIALECT)


__all__ = [
    "CopilotMcpEmitter",
    "render_copilot_permission_snippet",
]
