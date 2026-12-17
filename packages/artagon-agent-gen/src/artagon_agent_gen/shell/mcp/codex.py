"""OpenAI Codex MCP ConfigMergeEmitter using structural tomlkit OwnedTomlTables."""

from __future__ import annotations

import tomllib
from collections.abc import Mapping
from typing import cast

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

_CODEX_REL_PATH = RawSafeRelPath(".codex/config.toml")


def build_codex_tools_map(
    resolved: ResolvedMcpPermissions,
    srv_name: str,
) -> dict[str, dict[str, str]]:
    """Build deterministic Codex tools approval_mode map (`approve` or `prompt`, never `deny`)."""
    entry = resolved.servers.get(srv_name)
    if entry is None:
        return {}
    decisions: list[tuple[str, str]] = (
        [(t, "prompt") for t in entry.deny]
        + [(t, "prompt") for t in entry.ask]
        + [(t, "approve") for t in entry.allow]
    )
    out: dict[str, dict[str, str]] = {}
    for tool, approval_mode in sorted(decisions, key=lambda item: item[0]):
        if tool == "*":
            continue
        out[tool] = {"approval_mode": approval_mode}
    return out


def _existing_server_base_fields(
    existing_bytes: bytes | None,
    srv_name: str,
) -> dict[str, object]:
    """Preserve non-tool server settings when performing a permissions-only update."""
    if existing_bytes is None or not existing_bytes.strip():
        return {}
    try:
        parsed = tomllib.loads(existing_bytes.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError):
        return {}
    raw_ms = parsed.get("mcp_servers")
    if not isinstance(raw_ms, Mapping):
        return {}
    raw_srv = cast("Mapping[str, object]", raw_ms).get(srv_name)
    if not isinstance(raw_srv, Mapping):
        return {}
    srv_map = cast("Mapping[str, object]", raw_srv)
    return {k: v for k, v in srv_map.items() if k != "tools"}


def _build_codex_tables_payload(
    spec: McpEmitSpec,
    existing_bytes: bytes | None,
    *,
    redact: bool,
) -> dict[str, dict[str, object]]:
    tables: dict[str, dict[str, object]] = {}
    for key in sorted(spec.servers, key=str):
        srv_name = str(key)
        entry = build_toml_server_entry(spec.servers[key], redact=redact)
        if spec.resolved_permissions is not None:
            tools_map = build_codex_tools_map(spec.resolved_permissions, srv_name)
            if tools_map:
                entry["tools"] = tools_map
        tables[srv_name] = entry

    if spec.resolved_permissions is not None:
        for srv_name in sorted(spec.resolved_permissions.servers):
            if srv_name in tables:
                continue
            tools_map = build_codex_tools_map(spec.resolved_permissions, srv_name)
            if not tools_map:
                continue
            base = {} if redact else _existing_server_base_fields(existing_bytes, srv_name)
            tables[srv_name] = {**base, "tools": tools_map}
    return tables


class CodexMcpEmitter:
    """OpenAI Codex ConfigMergeEmitter owning [mcp_servers.<name>] structurally via tomlkit."""

    @property
    def harness(self) -> str:
        return HarnessId.CODEX.value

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
        return (_CODEX_REL_PATH,)

    def plan_files(
        self,
        spec: McpEmitSpec,
        snapshots: Mapping[SafeRelPath, ExistingFileSnapshot],
    ) -> tuple[tuple[PlannedFile, ...], tuple[str, ...]]:
        existing = snapshot_bytes(snapshots, _CODEX_REL_PATH)
        if not spec.servers and spec.resolved_permissions is None and existing is None:
            return (), ()
        managed_data = _build_codex_tables_payload(spec, existing, redact=False)
        preview_data = _build_codex_tables_payload(spec, None, redact=True)
        if not managed_data and existing is None:
            return (), ()
        planned = build_toml_mcp_planned_file(
            harness=HarnessId.CODEX,
            rel_path=_CODEX_REL_PATH,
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
        _ = resolved
        return None


__all__ = [
    "CodexMcpEmitter",
    "build_codex_tools_map",
]
