"""Pure MCP sync planner and exhaustive emitter dispatch (zero isinstance downcasts)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import assert_never

from artagon_agent_gen.domain.collections import PersistentMap, pmap_empty, pmap_from
from artagon_agent_gen.domain.config.plan import ConfigPlan, PlannedFile
from artagon_agent_gen.domain.config.scope import PinnedRootId, ProjectScope, UserScope
from artagon_agent_gen.domain.harnesses.ids import (
    ACTIVE_MCP_TARGETS,
    DefaultMcpTargetId,
    HarnessId,
)
from artagon_agent_gen.domain.mcp.bundle import McpBundleScope, McpBundleSpec
from artagon_agent_gen.domain.mcp.catalog import McpToolGroupsCatalog
from artagon_agent_gen.domain.mcp.fleet import McpFleetPolicy
from artagon_agent_gen.domain.mcp.permissions import (
    ResolvedMcpPermissions,
    resolve_mcp_permissions,
)
from artagon_agent_gen.domain.mcp.policy import (
    ActiveMcpServerKey,
    McpPolicyPreset,
    McpPolicySpec,
)
from artagon_agent_gen.domain.mcp.servers import McpServerSpec
from artagon_agent_gen.domain.primitives import SafeRelPath
from artagon_agent_gen.ports.filesystem import ConfinedRoot, ExistingFileSnapshot, FilesystemPort
from artagon_agent_gen.shell.bootstrap import AppContext
from artagon_agent_gen.shell.mcp._ext_registry import (
    AnyMcpProviderId,
    get_extended_mcp_emitter,
)
from artagon_agent_gen.shell.mcp._fleet_gates import assert_scope_and_trust_gates
from artagon_agent_gen.shell.mcp._outcomes import (
    McpCheckOutcome,
    McpInitOutcome,
    McpPermissionsOutcome,
    McpPlanOutcome,
    McpSyncOutcome,
)
from artagon_agent_gen.shell.mcp._shared import McpEmitSpec, McpProviderEmitter
from artagon_agent_gen.shell.mcp.agy import AntigravityMcpEmitter
from artagon_agent_gen.shell.mcp.claude import ClaudeMcpEmitter
from artagon_agent_gen.shell.mcp.codex import CodexMcpEmitter
from artagon_agent_gen.shell.mcp.copilot import CopilotMcpEmitter
from artagon_agent_gen.shell.mcp.grok import GrokMcpEmitter
from artagon_agent_gen.shell.mcp.kimi import KimiMcpEmitter

_CLAUDE_EMITTER = ClaudeMcpEmitter()
_CODEX_EMITTER = CodexMcpEmitter()
_AGY_EMITTER = AntigravityMcpEmitter()
_KIMI_EMITTER = KimiMcpEmitter()
_COPILOT_EMITTER = CopilotMcpEmitter()
_GROK_EMITTER = GrokMcpEmitter()


def _get_active_mcp_emitter(provider: DefaultMcpTargetId) -> McpProviderEmitter:
    match provider:
        case HarnessId.CLAUDE:
            return _CLAUDE_EMITTER
        case HarnessId.CODEX:
            return _CODEX_EMITTER
        case HarnessId.ANTIGRAVITY:
            return _AGY_EMITTER
        case HarnessId.KIMI:
            return _KIMI_EMITTER
        case HarnessId.COPILOT:
            return _COPILOT_EMITTER
        case HarnessId.GROK:
            return _GROK_EMITTER
    assert_never(provider)


def get_mcp_emitter(provider: AnyMcpProviderId) -> McpProviderEmitter:
    """Exhaustive provider -> McpProviderEmitter dispatch (zero isinstance downcasts)."""
    match provider:
        case (
            HarnessId.CLAUDE
            | HarnessId.CODEX
            | HarnessId.COPILOT
            | HarnessId.ANTIGRAVITY
            | HarnessId.KIMI
            | HarnessId.GROK
        ):
            return _get_active_mcp_emitter(provider)
        case (
            HarnessId.GEMINI
            | HarnessId.ANTIGRAVITY_IDE
            | HarnessId.CURSOR
            | HarnessId.WINDSURF
            | HarnessId.QWEN
            | HarnessId.OPENCODE
        ):
            return get_extended_mcp_emitter(provider)
    assert_never(provider)


def append_unique_strings(target: list[str], incoming: Sequence[str]) -> None:
    """Append strings preserving first-seen deterministic order."""
    for item in incoming:
        if item not in target:
            target.append(item)


def _select_servers(
    servers: Mapping[ActiveMcpServerKey, McpServerSpec],
    policy: McpPolicySpec,
    fleet: McpFleetPolicy,
) -> tuple[PersistentMap[ActiveMcpServerKey, McpServerSpec], tuple[str, ...]]:
    excluded = frozenset(policy.expanded_exclude(fleet))
    included = policy.expanded_include(fleet)
    allowed = frozenset(included) if included else None
    pairs = [
        (key, servers[key])
        for key in sorted(servers, key=str)
        if str(key) not in excluded and (allowed is None or str(key) in allowed)
    ]
    selected: PersistentMap[ActiveMcpServerKey, McpServerSpec] = (
        pmap_from(pairs) if pairs else pmap_empty()
    )
    selected_names = {str(k) for k in selected}
    names = (
        tuple(sorted((selected_names | set(allowed)) - set(excluded)))
        if allowed is not None
        else tuple(sorted(selected_names))
    )
    return selected, names


def _is_policy_trusted(scope: McpBundleScope, *, explicit_trust: bool) -> bool:
    match scope:
        case UserScope():
            return True
        case ProjectScope(trust_policy=tp):
            return bool(tp or explicit_trust)
    assert_never(scope)


def _snapshot_provider_paths(
    providers: tuple[AnyMcpProviderId, ...],
    scope: McpBundleScope,
    root: ConfinedRoot | None,
    fs: FilesystemPort,
    *,
    shared_project_mcp: bool,
    include_permissions: bool,
) -> dict[SafeRelPath, ExistingFileSnapshot]:
    snapshots: dict[SafeRelPath, ExistingFileSnapshot] = {}
    if root is None:
        return snapshots
    for provider in providers:
        emitter = get_mcp_emitter(provider)
        for rel_path in emitter.target_paths(
            scope,
            shared_project_mcp=shared_project_mcp,
            include_permissions=include_permissions,
        ):
            if rel_path not in snapshots:
                snapshots[rel_path] = fs.read_regular_snapshot(root, rel_path)
    return snapshots


def plan_mcp_sync(
    *,
    scope: McpBundleScope,
    servers: Mapping[ActiveMcpServerKey, McpServerSpec],
    policy: McpPolicySpec,
    catalog: McpToolGroupsCatalog,
    ctx: AppContext,
    root: ConfinedRoot | None,
    root_id: PinnedRootId,
    providers: tuple[AnyMcpProviderId, ...] = ACTIVE_MCP_TARGETS,
    preset_override: McpPolicyPreset | None = None,
    trust_policy: bool = False,
    render_permissions: bool = True,
) -> McpPlanOutcome:
    """Plan deterministic MCP config and permission merges without mutating disk."""
    fleet = catalog.fleet_policy
    selected, effective_names = _select_servers(servers, policy, fleet)
    assert_scope_and_trust_gates(scope, selected, effective_names, policy, ctx, fleet)
    has_perms = render_permissions and (
        preset_override is not None or policy.has_permissions_config()
    )
    trusted = _is_policy_trusted(scope, explicit_trust=trust_policy)
    shared_mcp = (
        isinstance(scope, ProjectScope)
        and HarnessId.CLAUDE in providers
        and HarnessId.COPILOT in providers
    )
    snapshots = _snapshot_provider_paths(
        providers, scope, root, ctx.fs, shared_project_mcp=shared_mcp, include_permissions=has_perms
    )
    resolved_map: dict[AnyMcpProviderId, ResolvedMcpPermissions] = {}
    planned_files: list[PlannedFile] = []
    warnings: list[str] = []
    for provider in providers:
        resolved = (
            resolve_mcp_permissions(
                policy,
                effective_names,
                catalog,
                trusted=trusted,
                provider=provider,
                preset_override=preset_override,
            )
            if has_perms
            else None
        )
        if resolved is not None:
            resolved_map[provider] = resolved
            append_unique_strings(warnings, resolved.warnings)
        emit_spec = McpEmitSpec(
            scope=scope,
            servers=selected,
            resolved_permissions=resolved,
            enabled_servers=effective_names,
            shared_project_mcp=shared_mcp,
            root_id=root_id,
        )
        files, emit_warnings = get_mcp_emitter(provider).plan_files(emit_spec, snapshots)
        planned_files.extend(files)
        append_unique_strings(warnings, emit_warnings)
    return McpPlanOutcome(
        scope=scope,
        providers=providers,
        effective_servers=effective_names,
        plan=ConfigPlan.from_files(planned_files, warnings=tuple(warnings)),
        snapshots=snapshots,
        resolved_permissions=resolved_map,
        warnings=tuple(warnings),
    )


def resolve_effective_bundle_scope(
    bundle: McpBundleSpec,
    *,
    scope_override: McpBundleScope | None = None,
    shared_permissions: bool | None = None,
    trust_policy: bool = False,
) -> McpBundleScope:
    """Resolve effective bundle scope combining bundle defaults with explicit CLI overrides."""
    base = scope_override if scope_override is not None else bundle.scope
    if not isinstance(base, ProjectScope):
        return base
    inherited_shared = (
        bundle.scope.shared_permissions if isinstance(bundle.scope, ProjectScope) else False
    )
    inherited_trust = bundle.scope.trust_policy if isinstance(bundle.scope, ProjectScope) else False
    eff_shared = (
        shared_permissions
        if shared_permissions is not None
        else (base.shared_permissions or inherited_shared)
    )
    return ProjectScope(
        kind="project",
        shared_permissions=eff_shared,
        trust_policy=bool(base.trust_policy or inherited_trust or trust_policy),
    )


__all__ = [
    "McpCheckOutcome",
    "McpInitOutcome",
    "McpPermissionsOutcome",
    "McpPlanOutcome",
    "McpSyncOutcome",
    "append_unique_strings",
    "assert_scope_and_trust_gates",
    "get_mcp_emitter",
    "plan_mcp_sync",
    "resolve_effective_bundle_scope",
]
