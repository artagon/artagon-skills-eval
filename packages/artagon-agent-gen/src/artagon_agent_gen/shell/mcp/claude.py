"""Claude Code MCP ConfigMergeEmitter (.claude.json/.mcp.json + .claude/settings[.local].json)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import assert_never

from artagon_agent_gen.domain.config.plan import PlannedFile
from artagon_agent_gen.domain.config.scope import ProjectScope, UserScope, WriteDestination
from artagon_agent_gen.domain.config.strategy import AdditiveJsonObject
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.mcp.bundle import McpBundleScope
from artagon_agent_gen.domain.primitives import RawSafeRelPath, SafeRelPath
from artagon_agent_gen.ports.filesystem import ExistingFileSnapshot
from artagon_agent_gen.shell.mcp._claude_settings import (
    merge_claude_settings_doc,
    parse_existing_claude_settings,
)
from artagon_agent_gen.shell.mcp._json_dialect import JsonMcpDialect
from artagon_agent_gen.shell.mcp._json_emitter import DataDrivenJsonMcpEmitter
from artagon_agent_gen.shell.mcp._shared import McpEmitSpec, scope_settings_mode, snapshot_bytes

_CLAUDE_DIALECT = JsonMcpDialect(stdio_type="stdio", remote_type="transport", emit_cwd=False)


class ClaudeMcpEmitter(DataDrivenJsonMcpEmitter):
    """Claude Code ConfigMergeEmitter for MCP servers and settings permissions."""

    def __init__(self) -> None:
        super().__init__(HarnessId.CLAUDE, _CLAUDE_DIALECT)

    def settings_rel_path(self, scope: McpBundleScope) -> SafeRelPath:
        match scope:
            case UserScope():
                return RawSafeRelPath(".claude/settings.json")
            case ProjectScope(shared_permissions=shared):
                return RawSafeRelPath(
                    ".claude/settings.json" if shared else ".claude/settings.local.json"
                )
        assert_never(scope)

    def target_paths(
        self,
        scope: McpBundleScope,
        *,
        shared_project_mcp: bool = False,
        include_permissions: bool = True,
    ) -> tuple[SafeRelPath, ...]:
        base = super().target_paths(
            scope, shared_project_mcp=shared_project_mcp, include_permissions=include_permissions
        )
        return (*base, self.settings_rel_path(scope)) if include_permissions else base

    def _plan_settings_file(
        self,
        spec: McpEmitSpec,
        snapshots: Mapping[SafeRelPath, ExistingFileSnapshot],
    ) -> tuple[PlannedFile | None, tuple[str, ...]]:
        if spec.resolved_permissions is None:
            return None, ()
        perm_path = self.settings_rel_path(spec.scope)
        existing_doc = parse_existing_claude_settings(snapshot_bytes(snapshots, perm_path))
        shared = isinstance(spec.scope, UserScope) or spec.scope.shared_permissions
        merged_doc, perm_warnings = merge_claude_settings_doc(
            existing_doc,
            spec.resolved_permissions,
            shared=shared,
            enabled_servers=spec.enabled_servers,
            rel_path=str(perm_path),
        )
        text = json.dumps(merged_doc, indent=2, sort_keys=True) + "\n"
        strategy = AdditiveJsonObject(
            kind="additive_json_object",
            managed_key_path=("permissions",),
            preserve_unmanaged=True,
            sort_keys=True,
            max_mode=scope_settings_mode(spec.scope),
        )
        planned = PlannedFile(
            destination=WriteDestination(
                harness=HarnessId.CLAUDE,
                surface="settings",
                scope=spec.scope,
                rel_path=perm_path,
                root_id=spec.root_id,
            ),
            operations=(strategy,),
            content=text,
            preview_content=text,
            is_secret_bearing=False,
        )
        return planned, perm_warnings

    def plan_files(
        self,
        spec: McpEmitSpec,
        snapshots: Mapping[SafeRelPath, ExistingFileSnapshot],
    ) -> tuple[tuple[PlannedFile, ...], tuple[str, ...]]:
        files, _ = super().plan_files(spec, snapshots)
        perm_file, perm_warnings = self._plan_settings_file(spec, snapshots)
        if perm_file is None:
            return files, perm_warnings
        return (*files, perm_file), perm_warnings


__all__ = [
    "ClaudeMcpEmitter",
    "merge_claude_settings_doc",
]
