"""Confined CLI input resolution and atomic schema export helpers for MCP commands."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from artagon_agent_gen.domain.collections import PersistentMap, pmap_empty
from artagon_agent_gen.domain.config.scope import UserScope
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import ACTIVE_MCP_TARGETS, McpTargetId
from artagon_agent_gen.domain.mcp.bundle import McpBundleScope
from artagon_agent_gen.domain.mcp.catalog import McpToolGroupsCatalog
from artagon_agent_gen.domain.mcp.fleet import DEFAULT_MCP_FLEET_POLICY, McpFleetPolicy
from artagon_agent_gen.domain.mcp.policy import ActiveMcpServerKey, McpPolicyPreset, McpPolicySpec
from artagon_agent_gen.domain.mcp.servers import McpServerSpec
from artagon_agent_gen.domain.primitives import RawSafeRelPath
from artagon_agent_gen.ports.filesystem import WriteEntry
from artagon_agent_gen.shell.bootstrap import AppContext, open_confined_root
from artagon_agent_gen.shell.loaders.mcp import (
    load_mcp_bundle,
    load_mcp_policy,
    load_mcp_policy_from_root,
    load_mcp_servers_map,
    load_tool_groups_catalog,
)
from artagon_agent_gen.shell.mcp._ext_registry import (
    AnyMcpProviderId,
    parse_extended_mcp_provider,
)
from artagon_agent_gen.shell.mcp._helpers import (
    McpSchemaScope,
    export_mcp_schema,
    export_mcp_schema_dict,
    parse_preset_token,
    parse_provider_tokens,
    policy_rel_path_for_scope,
    resolve_scope_and_root,
)
from artagon_agent_gen.shell.mcp._planner import resolve_effective_bundle_scope
from artagon_agent_gen.shims.paths import validate_safe_rel_path


@dataclass(frozen=True, slots=True, kw_only=True)
class ResolvedMcpCliInputs:
    """Validated inputs assembled from CLI flags, bundle specs, and discovered policies."""

    target_root: Path
    scope: McpBundleScope
    servers: PersistentMap[ActiveMcpServerKey, McpServerSpec]
    policy: McpPolicySpec
    catalog: McpToolGroupsCatalog
    providers: tuple[McpTargetId, ...]
    preset: McpPolicyPreset | None
    trusted: bool


def _reject_conflicting_spec_and_policy(spec: Path | None, policy_path: Path | None) -> None:
    if spec is not None and policy_path is not None:
        raise DomainError(
            "Cannot combine --spec with --policy; embed policy in --spec or use --servers",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )


def _discover_policy_for_root(
    policy_path: Path | None,
    scope: McpBundleScope,
    target_root: Path,
    ctx: AppContext,
) -> McpPolicySpec:
    if policy_path is not None:
        return load_mcp_policy(policy_path, fs=ctx.fs)
    if not target_root.exists():
        return McpPolicySpec()
    with open_confined_root(ctx, target_root, writable=False) as root:
        loaded = load_mcp_policy_from_root(root, policy_rel_path_for_scope(scope), ctx.fs)
    return loaded if loaded is not None else McpPolicySpec()


def resolve_mcp_cli_inputs(
    *,
    ctx: AppContext,
    spec: Path | None,
    policy_path: Path | None,
    servers_path: Path | None,
    tool_groups: Path | None,
    is_global: bool,
    project: Path | None,
    output_root: Path | None,
    raw_providers: list[str] | None,
    raw_preset: str | None,
    shared_permissions: bool = False,
    trust_policy: bool = False,
) -> ResolvedMcpCliInputs:
    """Resolve and validate CLI inputs for mcp sync, check, and print-permissions."""
    _reject_conflicting_spec_and_policy(spec, policy_path)
    explicit_scope, target_root = resolve_scope_and_root(
        is_global=is_global,
        project=project,
        output_root=output_root,
        home_dir=ctx.env.home_dir(),
        shared_permissions=shared_permissions,
        trust_policy=trust_policy,
    )
    providers_override = parse_provider_tokens(raw_providers)
    preset = parse_preset_token(raw_preset)
    catalog = load_tool_groups_catalog(tool_groups, fs=ctx.fs, env=ctx.env)

    if spec is not None:
        bundle = load_mcp_bundle(spec, fs=ctx.fs)
        eff_scope = resolve_effective_bundle_scope(
            bundle,
            scope_override=explicit_scope,
            shared_permissions=True if shared_permissions else None,
            trust_policy=trust_policy,
        )
        trusted = isinstance(eff_scope, UserScope) or eff_scope.trust_policy
        return ResolvedMcpCliInputs(
            target_root=target_root,
            scope=eff_scope,
            servers=bundle.servers,
            policy=bundle.policy,
            catalog=catalog,
            providers=bundle.effective_providers(providers_override),
            preset=preset,
            trusted=trusted,
        )

    eff_scope = explicit_scope if explicit_scope is not None else UserScope(kind="user")
    eff_policy = _discover_policy_for_root(policy_path, eff_scope, target_root, ctx)
    eff_servers: PersistentMap[ActiveMcpServerKey, McpServerSpec] = (
        load_mcp_servers_map(servers_path, fs=ctx.fs) if servers_path is not None else pmap_empty()
    )
    eff_providers = providers_override or eff_policy.agents or ACTIVE_MCP_TARGETS
    trusted = isinstance(eff_scope, UserScope) or trust_policy
    return ResolvedMcpCliInputs(
        target_root=target_root,
        scope=eff_scope,
        servers=eff_servers,
        policy=eff_policy,
        catalog=catalog,
        providers=eff_providers,
        preset=preset,
        trusted=trusted,
    )


def write_mcp_schema_file(
    output: Path,
    scope: McpSchemaScope,
    ctx: AppContext,
) -> str:
    """Render and atomically write a Draft 2020-12 MCP schema file via FilesystemPort."""
    rendered = export_mcp_schema(scope=scope)
    try:
        rel_name = RawSafeRelPath(validate_safe_rel_path(output.name))
    except ValueError as exc:
        raise DomainError(
            "Invalid schema output filename",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
        ) from exc
    with open_confined_root(ctx, output.parent, writable=True) as root:
        _ = ctx.fs.write_atomic_cas(
            root,
            WriteEntry(rel_path=rel_name, payload=rendered.encode("utf-8"), mode=0o644),
        )
    return rendered


def build_mcp_schema_envelope(scope: McpSchemaScope, output: Path | None) -> dict[str, object]:
    """Build the `mcp schema --format json` envelope (inline schema or written output path)."""
    envelope: dict[str, object] = {
        "ok": True,
        "command": "mcp schema",
        "exit_code": int(ExitCode.OK),
        "scope": scope,
    }
    if output is None:
        envelope["schema"] = export_mcp_schema_dict(scope)
    else:
        envelope["output"] = str(output)
    return envelope


def _parse_one_cli_provider(token: str) -> AnyMcpProviderId:
    try:
        return parse_extended_mcp_provider(token)
    except ValueError as exc:
        raise DomainError(
            "Unknown or unsupported MCP provider target",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.UNKNOWN_TARGET,
        ) from exc


def parse_cli_mcp_providers(
    raw_providers: Sequence[str] | None,
) -> tuple[AnyMcpProviderId, ...] | None:
    """Parse repeatable/CSV provider CLI tokens across all 12 standalone MCP providers."""
    if not raw_providers:
        return None
    parsed: list[AnyMcpProviderId] = []
    for entry in raw_providers:
        for token in entry.split(","):
            cleaned = token.strip()
            if cleaned and (prov := _parse_one_cli_provider(cleaned)) not in parsed:
                parsed.append(prov)
    return tuple(parsed) if parsed else None


def resolve_init_fleet_policy(
    tool_groups: Path | None, ctx: AppContext, *, detect: bool
) -> McpFleetPolicy:
    """Load catalog fleet policy for `mcp init` only when markers or an explicit catalog apply."""
    if tool_groups is None and not detect:
        return DEFAULT_MCP_FLEET_POLICY
    return load_tool_groups_catalog(tool_groups, fs=ctx.fs, env=ctx.env).fleet_policy


__all__ = [
    "ResolvedMcpCliInputs",
    "build_mcp_schema_envelope",
    "parse_cli_mcp_providers",
    "resolve_init_fleet_policy",
    "resolve_mcp_cli_inputs",
    "write_mcp_schema_file",
]
