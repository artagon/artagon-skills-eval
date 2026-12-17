"""Grok Build MCP ConfigMergeEmitter using structural OwnedTomlTables on .grok/config.toml."""

from __future__ import annotations

from collections.abc import Mapping

import tomlkit

from artagon_agent_gen.domain.config.plan import PlannedFile
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.mcp.bundle import McpBundleScope
from artagon_agent_gen.domain.mcp.permissions import ResolvedMcpPermissions
from artagon_agent_gen.domain.primitives import RawSafeRelPath, SafeRelPath
from artagon_agent_gen.ports.emitter import PermissionView, PlannedMergeOp
from artagon_agent_gen.ports.filesystem import ExistingFileSnapshot
from artagon_agent_gen.shell.mcp._shared import (
    McpEmitSpec,
    build_toml_mcp_planned_file,
    build_toml_server_entry,
    planned_files_to_merge_ops,
    snapshot_bytes,
)
from artagon_agent_gen.shell.mcp.codex import build_codex_tools_map

_GROK_REL_PATH = RawSafeRelPath(".grok/config.toml")


def render_grok_permission_snippet(resolved: ResolvedMcpPermissions) -> str:
    """Render Grok CLI advisory TOML tool approval blocks without comment interpolation."""
    header = "# === Grok CLI (~/.grok/config.toml / .grok/config.toml — advisory snippet) ==="
    doc = tomlkit.document()
    ms = tomlkit.table(is_super_table=True)
    has_any = False
    for srv in sorted(resolved.servers):
        tools_map = build_codex_tools_map(resolved, srv)
        if not tools_map:
            continue
        has_any = True
        srv_super = tomlkit.table(is_super_table=True)
        tools_super = tomlkit.table(is_super_table=True)
        for tool_name in sorted(tools_map):
            tool_tbl = tomlkit.table()
            _ = tool_tbl.add("approval_mode", tools_map[tool_name]["approval_mode"])
            _ = tools_super.add(tool_name, tool_tbl)
        _ = srv_super.add("tools", tools_super)
        _ = ms.add(srv, srv_super)
    if not has_any:
        return f"{header}\n# (no Grok MCP permission blocks resolved)\n"
    _ = doc.add("mcp_servers", ms)
    body = doc.as_string().rstrip("\n")
    return f"{header}\n{body}\n"


class GrokMcpEmitter:
    """Grok Build ConfigMergeEmitter owning [mcp_servers.<name>] structurally via tomlkit."""

    @property
    def harness(self) -> str:
        return HarnessId.GROK.value

    @property
    def surface(self) -> str:
        return "mcp"

    def target_paths(
        self,
        scope: McpBundleScope,
        *,
        shared_project_mcp: bool = False,
        include_permissions: bool = True,
    ) -> tuple[SafeRelPath, ...]:
        _ = (scope, shared_project_mcp, include_permissions)
        return (_GROK_REL_PATH,)

    def plan_files(
        self,
        spec: McpEmitSpec,
        snapshots: Mapping[SafeRelPath, ExistingFileSnapshot],
    ) -> tuple[tuple[PlannedFile, ...], tuple[str, ...]]:
        existing = snapshot_bytes(snapshots, _GROK_REL_PATH)
        if not spec.servers and existing is None:
            return (), ()
        managed_data = {
            str(key): build_toml_server_entry(spec.servers[key], redact=False)
            for key in sorted(spec.servers, key=str)
        }
        preview_data = {
            str(key): build_toml_server_entry(spec.servers[key], redact=True)
            for key in sorted(spec.servers, key=str)
        }
        planned = build_toml_mcp_planned_file(
            harness=HarnessId.GROK,
            rel_path=_GROK_REL_PATH,
            spec=spec,
            snapshots=snapshots,
            managed_tables_data=managed_data,
            preview_tables_data=preview_data,
        )
        return (planned,), ()

    def plan(
        self,
        spec: McpEmitSpec,
        snapshots: Mapping[SafeRelPath, ExistingFileSnapshot],
        permissions: PermissionView,
    ) -> tuple[PlannedMergeOp, ...]:
        _ = permissions
        files, _ = self.plan_files(spec, snapshots)
        return planned_files_to_merge_ops(files)

    def render_permission_snippet(self, resolved: ResolvedMcpPermissions) -> str | None:
        return render_grok_permission_snippet(resolved)


__all__ = [
    "GrokMcpEmitter",
    "render_grok_permission_snippet",
]
