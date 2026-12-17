"""Shared pure DTOs, protocol, secret translation, and JSON merge helpers for MCP emitters."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, assert_never

from artagon_agent_gen.domain.collections import PersistentMap
from artagon_agent_gen.domain.config.plan import PlannedFile
from artagon_agent_gen.domain.config.scope import (
    PinnedRootId,
    ProjectScope,
    UserScope,
    WriteDestination,
)
from artagon_agent_gen.domain.config.strategy import AdditiveJsonObject, OwnedTomlTables
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.mcp.bundle import McpBundleScope
from artagon_agent_gen.domain.mcp.permissions import ResolvedMcpPermissions
from artagon_agent_gen.domain.mcp.policy import ActiveMcpServerKey
from artagon_agent_gen.domain.mcp.servers import (
    McpServerSpec,
    SseMcpServer,
    StdioMcpServer,
    StreamableHttpMcpServer,
)
from artagon_agent_gen.domain.primitives import FileMode, McpServerKey, RawMcpServerKey, SafeRelPath
from artagon_agent_gen.domain.security.redaction import (
    REDACTED_PLACEHOLDER,
    redact_args,
    redact_mcp_payload,
    redact_url,
)
from artagon_agent_gen.domain.security.secrets import (
    EnvRefValue,
    LiteralSecretValue,
    McpSecretOrRef,
)
from artagon_agent_gen.ports.emitter import ConfigMergeEmitter, PermissionView, PlannedMergeOp
from artagon_agent_gen.ports.filesystem import ExistingFileSnapshot
from artagon_agent_gen.shell.config.executor import compute_plan_mode_cap
from artagon_agent_gen.shell.config.json_merge import apply_additive_json_merge
from artagon_agent_gen.shell.config.toml_merge import apply_owned_toml_tables


@dataclass(frozen=True, slots=True, kw_only=True)
class McpEmitSpec:
    """Immutable per-provider planning input passed to every MCP ConfigMergeEmitter."""

    scope: McpBundleScope
    servers: PersistentMap[ActiveMcpServerKey, McpServerSpec]
    resolved_permissions: ResolvedMcpPermissions | None = None
    enabled_servers: tuple[str, ...] = ()
    shared_project_mcp: bool = False
    root_id: PinnedRootId


class McpProviderEmitter(ConfigMergeEmitter[McpEmitSpec], Protocol):
    """Uniform protocol implemented by all 6 MCP providers (zero isinstance downcasts)."""

    def target_paths(
        self,
        scope: McpBundleScope,
        *,
        shared_project_mcp: bool = False,
        include_permissions: bool = True,
    ) -> tuple[SafeRelPath, ...]: ...

    def plan_files(
        self,
        spec: McpEmitSpec,
        snapshots: Mapping[SafeRelPath, ExistingFileSnapshot],
    ) -> tuple[tuple[PlannedFile, ...], tuple[str, ...]]: ...

    def render_permission_snippet(self, resolved: ResolvedMcpPermissions) -> str | None: ...


def resolve_secret_or_ref(value: McpSecretOrRef, *, redact: bool = False) -> str:
    """Render an EnvRefValue as `${VAR}` or unwrap LiteralSecretValue (redacted when requested)."""
    if redact:
        return REDACTED_PLACEHOLDER
    match value:
        case EnvRefValue(env_var=env_var):
            return f"${{{env_var}}}"
        case LiteralSecretValue(value=secret):
            return secret.get_secret_value()
    assert_never(value)


def resolve_env_map[K: str](
    env: Mapping[K, McpSecretOrRef], *, redact: bool = False
) -> dict[str, str]:
    """Translate a typed env/header mapping into a canonically sorted string dict."""
    return {str(k): resolve_secret_or_ref(env[k], redact=redact) for k in sorted(env, key=str)}


def headers_with_bearer_translation(
    server: StreamableHttpMcpServer | SseMcpServer, *, redact: bool = False
) -> dict[str, str]:
    """Build sorted HTTP headers translating bearer_token_env_var into Authorization."""
    headers = resolve_env_map(server.headers, redact=redact)
    if server.bearer_token_env_var is not None:
        headers["Authorization"] = (
            REDACTED_PLACEHOLDER if redact else f"Bearer ${{{server.bearer_token_env_var}}}"
        )
    return headers


def scope_secret_mode(scope: McpBundleScope) -> FileMode:
    """Return fail-closed 0o600 mode for secret-bearing MCP configs across scopes."""
    match scope:
        case UserScope() | ProjectScope():
            return 0o600
    assert_never(scope)


def scope_settings_mode(scope: McpBundleScope) -> FileMode:
    """Return 0o600 for user-scope settings and 0o644 for project-scope non-secret settings."""
    match scope:
        case UserScope():
            return 0o600
        case ProjectScope():
            return 0o644
    assert_never(scope)


def snapshot_bytes(
    snapshots: Mapping[SafeRelPath, ExistingFileSnapshot], rel_path: SafeRelPath
) -> bytes | None:
    """Extract existing raw bytes from pre-read snapshots or return None when absent."""
    snap = snapshots.get(rel_path)
    return snap.content if (snap is not None and snap.exists) else None


def build_json_mcp_planned_file(
    *,
    harness: HarnessId,
    rel_path: SafeRelPath,
    spec: McpEmitSpec,
    snapshots: Mapping[SafeRelPath, ExistingFileSnapshot],
    rendered_servers: Mapping[str, Mapping[str, object]],
    top_key: str = "mcpServers",
    preview_servers: Mapping[str, Mapping[str, object]] | None = None,
) -> PlannedFile:
    """Build a PlannedFile for a JSON MCP target via AdditiveJsonObject merge."""
    strategy = AdditiveJsonObject(
        kind="additive_json_object",
        managed_key_path=(top_key,),
        preserve_unmanaged=True,
        sort_keys=False,
        max_mode=scope_secret_mode(spec.scope),
    )
    merged = apply_additive_json_merge(
        snapshot_bytes(snapshots, rel_path), rendered_servers, strategy, rel_path=str(rel_path)
    )
    preview_src = preview_servers if preview_servers is not None else rendered_servers
    redacted = redact_mcp_payload({top_key: dict(preview_src)})
    preview = json.dumps(redacted, indent=2, sort_keys=True) + "\n"
    dest = WriteDestination(
        harness=harness, surface="mcp", scope=spec.scope, rel_path=rel_path, root_id=spec.root_id
    )
    return PlannedFile(
        destination=dest,
        operations=(strategy,),
        content=merged.decode("utf-8"),
        preview_content=preview,
        is_secret_bearing=True,
    )


def _attach_common_toml_fields(entry: dict[str, object], server: McpServerSpec) -> None:
    if not server.enabled or "enabled" in server.model_fields_set:
        entry["enabled"] = server.enabled
    if server.timeouts.startup_timeout_sec is not None:
        entry["startup_timeout_sec"] = server.timeouts.startup_timeout_sec
    if server.timeouts.tool_timeout_sec is not None:
        entry["tool_timeout_sec"] = server.timeouts.tool_timeout_sec
    if server.tool_filter.enabled_tools is not None:
        entry["enabled_tools"] = [str(t) for t in server.tool_filter.enabled_tools]
    if server.tool_filter.disabled_tools:
        entry["disabled_tools"] = [str(t) for t in server.tool_filter.disabled_tools]


def _build_toml_stdio(server: StdioMcpServer, *, redact: bool) -> dict[str, object]:
    entry: dict[str, object] = {"command": str(server.command)}
    if server.args:
        raw_args = tuple(str(a) for a in server.args)
        entry["args"] = list(redact_args(raw_args) if redact else raw_args)
    if server.cwd is not None:
        entry["cwd"] = str(server.cwd)
    _attach_common_toml_fields(entry, server)
    if server.env:
        entry["env"] = resolve_env_map(server.env, redact=redact)
    return entry


def _build_toml_remote(
    server: StreamableHttpMcpServer | SseMcpServer,
    *,
    redact: bool,
) -> dict[str, object]:
    entry: dict[str, object] = {"url": redact_url(server.url) if redact else server.url}
    if server.bearer_token_env_var is not None:
        entry["bearer_token_env_var"] = (
            REDACTED_PLACEHOLDER if redact else str(server.bearer_token_env_var)
        )
    _attach_common_toml_fields(entry, server)
    if server.headers:
        entry["http_headers"] = resolve_env_map(server.headers, redact=redact)
    return entry


def build_toml_server_entry(server: McpServerSpec, *, redact: bool = False) -> dict[str, object]:
    """Translate an McpServerSpec into a Codex/Grok TOML server mapping."""
    match server:
        case StdioMcpServer():
            return _build_toml_stdio(server, redact=redact)
        case StreamableHttpMcpServer() | SseMcpServer():
            return _build_toml_remote(server, redact=redact)
    assert_never(server)


def build_toml_mcp_planned_file(
    *,
    harness: HarnessId,
    rel_path: SafeRelPath,
    spec: McpEmitSpec,
    snapshots: Mapping[SafeRelPath, ExistingFileSnapshot],
    managed_tables_data: Mapping[str, Mapping[str, object]],
    preview_tables_data: Mapping[str, Mapping[str, object]],
) -> PlannedFile:
    """Build a PlannedFile for a TOML `[mcp_servers.<name>]` target via OwnedTomlTables."""
    managed_keys: tuple[McpServerKey, ...] = tuple(
        RawMcpServerKey(k) for k in sorted(managed_tables_data)
    )
    strategy = OwnedTomlTables(
        kind="owned_toml_tables",
        table_prefix="mcp_servers",
        managed_tables=managed_keys,
        max_mode=scope_secret_mode(spec.scope),
    )
    merged = apply_owned_toml_tables(
        snapshot_bytes(snapshots, rel_path), managed_tables_data, strategy
    )
    preview = apply_owned_toml_tables(None, preview_tables_data, strategy)
    dest = WriteDestination(
        harness=harness, surface="mcp", scope=spec.scope, rel_path=rel_path, root_id=spec.root_id
    )
    return PlannedFile(
        destination=dest,
        operations=(strategy,),
        content=merged.decode("utf-8"),
        preview_content=preview.decode("utf-8"),
        is_secret_bearing=True,
    )


def planned_files_to_merge_ops(files: Sequence[PlannedFile]) -> tuple[PlannedMergeOp, ...]:
    """Project PlannedFile instances into pure port-level PlannedMergeOp DTOs."""
    return tuple(
        PlannedMergeOp(
            rel_path=item.destination.rel_path,
            strategy_kind=item.operations[0].kind,
            payload=item.content.encode("utf-8"),
            mode=compute_plan_mode_cap(item),
            is_secret_bearing=item.is_secret_bearing,
        )
        for item in files
    )


def build_permission_view(resolved: ResolvedMcpPermissions | None) -> PermissionView:
    """Project ResolvedMcpPermissions into a read-only port PermissionView."""
    if resolved is None:
        return PermissionView()
    allow = [f"{s}:{t}" for s in sorted(resolved.servers) for t in resolved.servers[s].allow]
    ask = [f"{s}:{t}" for s in sorted(resolved.servers) for t in resolved.servers[s].ask]
    deny = [f"{s}:{t}" for s in sorted(resolved.servers) for t in resolved.servers[s].deny]
    return PermissionView(allow=tuple(allow), ask=tuple(ask), deny=tuple(deny))


__all__ = [
    "McpEmitSpec",
    "McpProviderEmitter",
    "build_json_mcp_planned_file",
    "build_permission_view",
    "build_toml_mcp_planned_file",
    "build_toml_server_entry",
    "headers_with_bearer_translation",
    "planned_files_to_merge_ops",
    "resolve_env_map",
    "resolve_secret_or_ref",
    "scope_secret_mode",
    "scope_settings_mode",
    "snapshot_bytes",
]
