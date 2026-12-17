"""Profile-driven pre-plan checks for JSON MCP targets (tool cap and `.jsonc` refusal)."""

from __future__ import annotations

from collections.abc import Mapping

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.capabilities import JsonMcpCaps
from artagon_agent_gen.domain.harnesses.profile import HarnessProfile
from artagon_agent_gen.domain.mcp.permissions import ResolvedServerPermissions
from artagon_agent_gen.domain.mcp.servers import McpServerSpec
from artagon_agent_gen.domain.primitives import RawMcpServerKey, SafeRelPath
from artagon_agent_gen.ports.filesystem import ExistingFileSnapshot
from artagon_agent_gen.shell.mcp._shared import McpEmitSpec


def _explicit_filter_tool_count(server: McpServerSpec) -> int | None:
    enabled_tools = server.tool_filter.enabled_tools
    if enabled_tools is None:
        return None
    if not enabled_tools:
        return 0
    concrete = {str(t) for t in enabled_tools if str(t) != "*"}
    return len(concrete) if concrete else None


def _server_resolved_tool_count(
    server: McpServerSpec | None,
    perm_entry: ResolvedServerPermissions | None,
) -> int:
    if server is not None:
        if not server.enabled:
            return 0
        explicit = _explicit_filter_tool_count(server)
        if explicit is not None:
            return explicit
    if perm_entry is None:
        return 0
    active = {t for t in (*perm_entry.allow, *perm_entry.ask) if t != "*"}
    disabled: set[str] = (
        {str(t) for t in server.tool_filter.disabled_tools} if server is not None else set()
    )
    return len(active - disabled)


def enforce_max_tools_cap(spec: McpEmitSpec, profile: HarnessProfile, caps: JsonMcpCaps) -> None:
    """Fail closed when resolved tools exceed the harness `max_tools_cap` (no-op without a cap)."""
    if caps.max_tools_cap is None:
        return
    perms = spec.resolved_permissions
    names = {str(key) for key in spec.servers}
    if perms is not None:
        names.update(perms.servers.keys())
    total_tools = sum(
        _server_resolved_tool_count(
            spec.servers.get(RawMcpServerKey(name)),
            perms.servers.get(name) if perms is not None else None,
        )
        for name in sorted(names)
    )
    if total_tools > caps.max_tools_cap:
        raise DomainError(
            f"{profile.display_name} MCP configuration exceeds max_tools_cap "
            f"({caps.max_tools_cap})",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
            details={"resolved_tools": total_tools, "max_tools_cap": caps.max_tools_cap},
        )


def _jsonc_unsupported() -> DomainError:
    return DomainError(
        "JSONC merge is unsupported; lossless comment preservation is unavailable",
        exit_code=ExitCode.IO_CONFIG,
        reason_code=ReasonCode.JSONC_MERGE_UNSUPPORTED,
    )


def reject_jsonc_targets(
    rel_path: SafeRelPath,
    jsonc_paths: tuple[SafeRelPath, ...],
    snapshots: Mapping[SafeRelPath, ExistingFileSnapshot],
) -> None:
    """Refuse a `.jsonc` target or an existing `.jsonc` sibling (comments cannot be preserved)."""
    if str(rel_path).lower().endswith(".jsonc"):
        raise _jsonc_unsupported()
    for jsonc_path in jsonc_paths:
        snap = snapshots.get(jsonc_path)
        if snap is not None and snap.exists:
            raise _jsonc_unsupported()


__all__ = ["enforce_max_tools_cap", "reject_jsonc_targets"]
