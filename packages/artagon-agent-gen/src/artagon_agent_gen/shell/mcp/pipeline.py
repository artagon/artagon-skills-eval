"""Imperative MCP sync, check, init, permissions, and schema orchestration entrypoints."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from functools import partial
from pathlib import Path

from artagon_agent_gen.domain.config.drift import DriftReport
from artagon_agent_gen.domain.config.scope import PinnedRootId, ProjectScope
from artagon_agent_gen.domain.harnesses.ids import ACTIVE_MCP_TARGETS, McpTargetId
from artagon_agent_gen.domain.mcp.bundle import McpBundleScope
from artagon_agent_gen.domain.mcp.catalog import McpToolGroupsCatalog
from artagon_agent_gen.domain.mcp.fleet import DEFAULT_MCP_FLEET_POLICY, McpFleetPolicy
from artagon_agent_gen.domain.mcp.permissions import (
    ResolvedMcpPermissions,
    resolve_mcp_permissions,
)
from artagon_agent_gen.domain.mcp.policy import (
    ActiveMcpServerKey,
    McpPolicyPreset,
    McpPolicySpec,
    collect_policy_permission_servers,
)
from artagon_agent_gen.domain.mcp.servers import McpServerSpec
from artagon_agent_gen.ports.filesystem import ConfinedRoot, WriteReport
from artagon_agent_gen.shell.bootstrap import AppContext, open_confined_root
from artagon_agent_gen.shell.config.executor import check_config_drift, execute_config_plan
from artagon_agent_gen.shell.mcp._change_report import (
    mcp_orphan_entries,
    missing_drift_for_plan,
    prune_mcp_plan,
    record_mcp_servers,
)
from artagon_agent_gen.shell.mcp._ext_registry import AnyMcpProviderId
from artagon_agent_gen.shell.mcp._fleet_gates import assert_fleet_scope_gates
from artagon_agent_gen.shell.mcp._helpers import (
    SNIPPET_MCP_PROVIDERS,
    build_init_policy_plan,
    detect_project_servers,
    export_mcp_schema,
    scan_project_home_path_leaks,
)
from artagon_agent_gen.shell.mcp._planner import (
    McpCheckOutcome,
    McpInitOutcome,
    McpPermissionsOutcome,
    McpPlanOutcome,
    McpSyncOutcome,
    append_unique_strings,
    get_mcp_emitter,
    plan_mcp_sync,
    resolve_effective_bundle_scope,
)
from artagon_agent_gen.shell.mcp._state_ledger import load_state_ledger, save_state_ledger


def sync_mcp(
    *,
    target_root: Path,
    scope: McpBundleScope,
    servers: Mapping[ActiveMcpServerKey, McpServerSpec],
    policy: McpPolicySpec,
    catalog: McpToolGroupsCatalog,
    ctx: AppContext,
    providers: tuple[AnyMcpProviderId, ...] = ACTIVE_MCP_TARGETS,
    preset_override: McpPolicyPreset | None = None,
    trust_policy: bool = False,
    render_permissions: bool = True,
    dry_run: bool = False,
    force: bool = False,
    prune: bool = False,
    collect_changes: bool = False,
) -> McpSyncOutcome:
    """Plan and atomically execute MCP config/permission sync through ConfinedRoot + CAS."""
    plan_for = partial(
        plan_mcp_sync,
        scope=scope,
        servers=servers,
        policy=policy,
        catalog=catalog,
        ctx=ctx,
        providers=providers,
        preset_override=preset_override,
        trust_policy=trust_policy,
        render_permissions=render_permissions,
    )
    if dry_run and not target_root.exists():
        virtual_root_id = PinnedRootId(dev=0, ino=0, canonical_root=str(target_root))
        planned = plan_for(root=None, root_id=virtual_root_id)
        virtual = missing_drift_for_plan(planned.plan) if collect_changes else None
        return McpSyncOutcome(planned=planned, report=WriteReport(), dry_run=True, changes=virtual)

    with open_confined_root(ctx, target_root, writable=not dry_run) as root:
        planned = plan_for(root=root, root_id=PinnedRootId.from_identity(root.root_id))
        outcome = _execute_sync(
            planned, root, ctx, dry_run=dry_run, force=force, prune=prune, changes=collect_changes
        )
    if outcome.report.error is not None:
        raise outcome.report.error
    return outcome


def _execute_sync(
    planned: McpPlanOutcome,
    root: ConfinedRoot,
    ctx: AppContext,
    *,
    dry_run: bool,
    force: bool,
    prune: bool,
    changes: bool,
) -> McpSyncOutcome:
    ledger = load_state_ledger(root, ctx.fs) if prune else None
    pruned = None
    if ledger is not None:
        planned, pruned = prune_mcp_plan(planned, ledger, dry_run=dry_run)
    drift = check_config_drift(planned.plan, root, ctx.fs) if changes else None
    report = execute_config_plan(
        planned.plan,
        root,
        ctx.fs,
        dry_run=dry_run,
        force=force,
        expected_snapshots=planned.snapshots,
    )
    if ledger is not None and not dry_run and report.error is None:
        save_state_ledger(root, ctx.fs, record_mcp_servers(ledger, planned))
    return McpSyncOutcome(
        planned=planned, report=report, dry_run=dry_run, changes=drift, prune=pruned
    )


def check_mcp(
    *,
    target_root: Path,
    scope: McpBundleScope,
    servers: Mapping[ActiveMcpServerKey, McpServerSpec],
    policy: McpPolicySpec,
    catalog: McpToolGroupsCatalog,
    ctx: AppContext,
    providers: tuple[AnyMcpProviderId, ...] = ACTIVE_MCP_TARGETS,
    preset_override: McpPolicyPreset | None = None,
    trust_policy: bool = False,
    render_permissions: bool = True,
    ci_mode: bool = False,
) -> McpCheckOutcome:
    """Read-only check verifying disk state matches planned MCP outputs with zero leaks."""
    with open_confined_root(ctx, target_root, writable=False) as root:
        root_id = PinnedRootId.from_identity(root.root_id)
        leaks = (
            scan_project_home_path_leaks(root, target_root, ctx, ci_mode=ci_mode)
            if isinstance(scope, ProjectScope)
            else ()
        )
        planned = plan_mcp_sync(
            scope=scope,
            servers=servers,
            policy=policy,
            catalog=catalog,
            ctx=ctx,
            root=root,
            root_id=root_id,
            providers=providers,
            preset_override=preset_override,
            trust_policy=trust_policy,
            render_permissions=render_permissions,
        )
        drift = check_config_drift(planned.plan, root, ctx.fs)
        orphans = mcp_orphan_entries(planned, load_state_ledger(root, ctx.fs))
    if orphans:
        merged = sorted((*drift.entries, *orphans), key=lambda e: (str(e.rel_path), e.kind.value))
        drift = DriftReport(entries=tuple(merged))
    return McpCheckOutcome(planned=planned, drift=drift, home_path_leaks=leaks)


def init_mcp_policy(
    *,
    target_root: Path,
    scope: McpBundleScope,
    ctx: AppContext,
    preset: McpPolicyPreset = McpPolicyPreset.DEVELOPER,
    providers: tuple[McpTargetId, ...] = (),
    detect: bool = False,
    force: bool = False,
    dry_run: bool = False,
    fleet: McpFleetPolicy = DEFAULT_MCP_FLEET_POLICY,
) -> McpInitOutcome:
    """Scaffold a validated MCP policy file via RefuseOverwrite and FilesystemPort."""
    with open_confined_root(ctx, target_root, writable=not dry_run) as root:
        root_id = PinnedRootId.from_identity(root.root_id)
        detected = detect_project_servers(root, ctx.fs, fleet.workspace_markers) if detect else ()
        policy, plan = build_init_policy_plan(
            scope,
            root_id,
            preset=preset,
            providers=providers,
            detected_servers=detected,
        )
        report = execute_config_plan(plan, root, ctx.fs, dry_run=dry_run, force=force)
    if report.error is not None:
        raise report.error
    planned_file = plan.files[0]
    return McpInitOutcome(
        policy=policy,
        rel_path=planned_file.destination.rel_path,
        preview=planned_file.preview_content,
        report=report,
        dry_run=dry_run,
    )


def print_mcp_permissions(
    *,
    policy: McpPolicySpec,
    servers: Sequence[str],
    catalog: McpToolGroupsCatalog,
    trusted: bool,
    providers: tuple[AnyMcpProviderId, ...] = SNIPPET_MCP_PROVIDERS,
    preset_override: McpPolicyPreset | None = None,
    scope: McpBundleScope | None = None,
) -> McpPermissionsOutcome:
    """Resolve per-provider permissions and advisory snippets without touching disk."""
    all_names = (*servers, *collect_policy_permission_servers(policy))
    assert_fleet_scope_gates(scope, all_names, catalog.fleet_policy)
    resolved_map: dict[AnyMcpProviderId, ResolvedMcpPermissions] = {}
    snippets: dict[AnyMcpProviderId, str] = {}
    warnings: list[str] = []
    for provider in providers:
        resolved = resolve_mcp_permissions(
            policy,
            servers,
            catalog,
            trusted=trusted,
            provider=provider,
            preset_override=preset_override,
        )
        resolved_map[provider] = resolved
        append_unique_strings(warnings, resolved.warnings)
        text = get_mcp_emitter(provider).render_permission_snippet(resolved)
        if text is not None:
            snippets[provider] = text
    return McpPermissionsOutcome(
        resolved=resolved_map,
        snippets=snippets,
        warnings=tuple(warnings),
    )


__all__ = [
    "McpCheckOutcome",
    "McpInitOutcome",
    "McpPermissionsOutcome",
    "McpPlanOutcome",
    "McpSyncOutcome",
    "check_mcp",
    "export_mcp_schema",
    "get_mcp_emitter",
    "init_mcp_policy",
    "plan_mcp_sync",
    "print_mcp_permissions",
    "resolve_effective_bundle_scope",
    "sync_mcp",
]
