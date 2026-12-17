"""Kimi Code MCP ConfigMergeEmitter (.kimi-code/mcp.json) and permission-rule snippet."""

from __future__ import annotations

from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.harnesses.profile import HarnessProfile
from artagon_agent_gen.domain.mcp.permissions import ResolvedMcpPermissions
from artagon_agent_gen.domain.mcp.servers import McpServerSpec
from artagon_agent_gen.shell.mcp._json_dialect import (
    JsonMcpDialect,
    attach_enabled_flag,
    resolve_tool_timeout_ms,
)
from artagon_agent_gen.shell.mcp._json_emitter import DataDrivenJsonMcpEmitter


def _kimi_timeouts(server: McpServerSpec) -> dict[str, int]:
    out: dict[str, int] = {}
    if server.timeouts.startup_timeout_ms is not None:
        out["startupTimeoutMs"] = server.timeouts.startup_timeout_ms
    elif server.timeouts.startup_timeout_sec is not None:
        out["startupTimeoutMs"] = server.timeouts.startup_timeout_sec * 1000
    tool_ms = resolve_tool_timeout_ms(server)
    if tool_ms is not None:
        out["toolTimeoutMs"] = tool_ms
    return out


def _attach_kimi_common(
    entry: dict[str, object], server: McpServerSpec, profile: HarnessProfile
) -> None:
    _ = profile
    attach_enabled_flag(entry, server)
    entry.update(_kimi_timeouts(server))
    if server.tool_filter.enabled_tools is not None:
        entry["enabledTools"] = [str(t) for t in server.tool_filter.enabled_tools]
    if server.tool_filter.disabled_tools:
        entry["disabledTools"] = [str(t) for t in server.tool_filter.disabled_tools]


def render_kimi_permission_snippet(resolved: ResolvedMcpPermissions) -> str:
    """Render Kimi `[[permission.rules]]` TOML ordered deny -> ask -> allow (first match wins)."""
    header = "# === Kimi Code CLI (~/.kimi-code/config.toml — first match wins) ==="
    rules: list[str] = []
    for decision in ("deny", "ask", "allow"):
        for srv in sorted(resolved.servers):
            entry = resolved.servers[srv]
            tools = (
                entry.deny
                if decision == "deny"
                else (entry.ask if decision == "ask" else entry.allow)
            )
            for tool in tools:
                rules.append(
                    f'[[permission.rules]]\ndecision = "{decision}"\npattern = "mcp__{srv}__{tool}"'
                )
    if not rules:
        return f"{header}\n# (no MCP permission rules resolved)\n"
    return header + "\n" + "\n\n".join(rules) + "\n"


_KIMI_DIALECT = JsonMcpDialect(
    raw_bearer_key="bearerTokenEnvVar",
    extras=_attach_kimi_common,
    permission_snippet=render_kimi_permission_snippet,
)


class KimiMcpEmitter(DataDrivenJsonMcpEmitter):
    """Kimi Code ConfigMergeEmitter for `.kimi-code/mcp.json`."""

    def __init__(self) -> None:
        super().__init__(HarnessId.KIMI, _KIMI_DIALECT)


__all__ = [
    "KimiMcpEmitter",
    "render_kimi_permission_snippet",
]
