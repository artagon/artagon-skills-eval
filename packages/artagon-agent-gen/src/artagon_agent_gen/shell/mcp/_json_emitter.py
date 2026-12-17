"""One data-driven JSON MCP ConfigMergeEmitter reading `HarnessProfile.mcp` plus a wire dialect."""

from __future__ import annotations

from collections.abc import Mapping
from typing import assert_never

from artagon_agent_gen.domain.config.plan import PlannedFile
from artagon_agent_gen.domain.config.scope import ProjectScope, UserScope
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.capabilities import JsonMcpCaps
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.harnesses.profile import HarnessProfile
from artagon_agent_gen.domain.harnesses.registry import HARNESS_REGISTRY
from artagon_agent_gen.domain.mcp.bundle import McpBundleScope
from artagon_agent_gen.domain.mcp.permissions import ResolvedMcpPermissions
from artagon_agent_gen.domain.primitives import RawSafeRelPath, SafeRelPath
from artagon_agent_gen.ports.emitter import PermissionView, PlannedMergeOp
from artagon_agent_gen.ports.filesystem import ExistingFileSnapshot
from artagon_agent_gen.shell.mcp._json_checks import enforce_max_tools_cap, reject_jsonc_targets
from artagon_agent_gen.shell.mcp._json_dialect import (
    DEFAULT_JSON_MCP_DIALECT,
    JsonMcpDialect,
    translate_json_server,
)
from artagon_agent_gen.shell.mcp._shared import (
    McpEmitSpec,
    build_json_mcp_planned_file,
    planned_files_to_merge_ops,
    snapshot_bytes,
)
from artagon_agent_gen.shims.paths import validate_safe_rel_path


def resolve_json_mcp_scope_paths(
    profile: HarnessProfile, caps: JsonMcpCaps, scope: McpBundleScope
) -> tuple[SafeRelPath, tuple[SafeRelPath, ...]]:
    """Return the primary JSON config path and refused `.jsonc` siblings from the profile."""
    scope_paths = profile.paths["mcp"]
    match scope:
        case UserScope():
            raw = str(scope_paths.user[0]).removeprefix("~/")
            primary = RawSafeRelPath(validate_safe_rel_path(raw))
            if not caps.jsonc_refusal:
                return primary, ()
            return primary, (RawSafeRelPath(validate_safe_rel_path(f"{raw}c")),)
        case ProjectScope():
            if not caps.project_scope_supported or not scope_paths.project:
                raise DomainError(
                    f"{profile.display_name} supports user-scope MCP configuration only",
                    exit_code=ExitCode.POLICY,
                    reason_code=ReasonCode.POLICY_VIOLATION,
                )
            jsonc = tuple(p for p in scope_paths.project if str(p).endswith(".jsonc"))
            return next(p for p in scope_paths.project if p not in jsonc), jsonc
    assert_never(scope)


class DataDrivenJsonMcpEmitter:
    """JSON MCP ConfigMergeEmitter for any harness whose profile declares `JsonMcpCaps`."""

    def __init__(
        self,
        harness_id: HarnessId,
        dialect: JsonMcpDialect = DEFAULT_JSON_MCP_DIALECT,
        *,
        target_rel_path: SafeRelPath | None = None,
    ) -> None:
        self._harness_id = harness_id
        self._dialect = dialect
        self._target_rel_path = target_rel_path

    @property
    def harness(self) -> str:
        return self._harness_id.value

    @property
    def surface(self) -> str:
        return "mcp"

    def _profile_and_caps(self) -> tuple[HarnessProfile, JsonMcpCaps]:
        profile = HARNESS_REGISTRY[self._harness_id]
        caps = profile.mcp
        if not isinstance(caps, JsonMcpCaps):
            raise DomainError(
                f"{profile.display_name} harness profile does not declare JSON MCP capabilities",
                exit_code=ExitCode.POLICY,
                reason_code=ReasonCode.POLICY_VIOLATION,
            )
        return profile, caps

    def _yields_shared_file(self, scope: McpBundleScope, shared_project_mcp: bool) -> bool:
        return (
            self._dialect.yields_shared_project_file
            and isinstance(scope, ProjectScope)
            and shared_project_mcp
        )

    def config_rel_path(self, scope: McpBundleScope) -> SafeRelPath:
        """Return the JSON config path for a scope (or the explicit override)."""
        if self._target_rel_path is not None:
            return self._target_rel_path
        profile, caps = self._profile_and_caps()
        return resolve_json_mcp_scope_paths(profile, caps, scope)[0]

    def target_paths(
        self,
        scope: McpBundleScope,
        *,
        shared_project_mcp: bool = False,
        include_permissions: bool = True,
    ) -> tuple[SafeRelPath, ...]:
        _ = include_permissions
        if self._yields_shared_file(scope, shared_project_mcp):
            return ()
        if self._target_rel_path is not None:
            return (self._target_rel_path,)
        profile, caps = self._profile_and_caps()
        primary, jsonc_paths = resolve_json_mcp_scope_paths(profile, caps, scope)
        return (primary, *jsonc_paths)

    def _render(
        self, spec: McpEmitSpec, profile: HarnessProfile, caps: JsonMcpCaps, *, redact: bool
    ) -> dict[str, dict[str, object]]:
        return {
            str(name): translate_json_server(
                spec.servers[name],
                profile=profile,
                caps=caps,
                dialect=self._dialect,
                redact=redact,
            )
            for name in sorted(spec.servers, key=str)
        }

    def plan_files(
        self,
        spec: McpEmitSpec,
        snapshots: Mapping[SafeRelPath, ExistingFileSnapshot],
    ) -> tuple[tuple[PlannedFile, ...], tuple[str, ...]]:
        if self._yields_shared_file(spec.scope, spec.shared_project_mcp):
            return (), ()
        profile, caps = self._profile_and_caps()
        primary, jsonc_paths = resolve_json_mcp_scope_paths(profile, caps, spec.scope)
        rel_path = self._target_rel_path if self._target_rel_path is not None else primary
        enforce_max_tools_cap(spec, profile, caps)
        if caps.jsonc_refusal:
            reject_jsonc_targets(rel_path, jsonc_paths, snapshots)
        if not spec.servers and snapshot_bytes(snapshots, rel_path) is None:
            return (), ()
        preview = (
            self._render(spec, profile, caps, redact=True)
            if self._dialect.redacted_preview
            else None
        )
        planned = build_json_mcp_planned_file(
            harness=self._harness_id,
            rel_path=rel_path,
            spec=spec,
            snapshots=snapshots,
            rendered_servers=self._render(spec, profile, caps, redact=False),
            top_key=caps.top_key,
            preview_servers=preview,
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
        hook = self._dialect.permission_snippet
        return hook(resolved) if hook is not None else None


__all__ = ["DataDrivenJsonMcpEmitter", "resolve_json_mcp_scope_paths"]
