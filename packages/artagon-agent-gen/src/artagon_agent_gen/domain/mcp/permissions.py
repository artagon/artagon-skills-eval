"""Pure MCP permission resolver maintaining exact parity with v1 precedence and trust gates."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import assert_never

from artagon_agent_gen.domain.collections import PersistentMap, pmap_empty, pmap_from
from artagon_agent_gen.domain.harnesses.ids import McpTargetId
from artagon_agent_gen.domain.mcp.catalog import McpToolGroupEntry, McpToolGroupsCatalog
from artagon_agent_gen.domain.mcp.policy import (
    McpAccessMode,
    McpPolicyPreset,
    McpPolicySpec,
    McpServerPolicy,
    McpServerPolicyEntry,
)
from artagon_agent_gen.domain.primitives import McpServerKey, RawMcpServerKey


@dataclass(frozen=True, slots=True, kw_only=True)
class ResolvedServerPermissions:
    """Resolved, pairwise-disjoint, sorted allow/ask/deny tool tuples for one MCP server."""

    server: str
    mode: McpAccessMode
    allow: tuple[str, ...]
    ask: tuple[str, ...]
    deny: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        """Serialize server permissions to a JSON-safe dictionary matching v1 wire shape."""
        return {
            "mode": self.mode.value,
            "allow": list(self.allow),
            "ask": list(self.ask),
            "deny": list(self.deny),
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class ResolvedMcpPermissions:
    """Resolved permissions across all selected servers plus diagnostic warnings."""

    servers: PersistentMap[str, ResolvedServerPermissions]
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """Serialize resolved permissions to a JSON-safe dictionary matching v1 wire shape."""
        return {
            "servers": {srv: self.servers[srv].to_dict() for srv in sorted(self.servers)},
            "warnings": list(self.warnings),
        }


def _to_policy(entry: McpServerPolicyEntry | None) -> McpServerPolicy:
    if entry is None:
        return McpServerPolicy()
    if isinstance(entry, McpAccessMode):
        return McpServerPolicy(mode=entry)
    return entry


def _merge_server_policies(
    base: McpServerPolicyEntry | None,
    override: McpServerPolicyEntry | None,
) -> McpServerPolicy:
    b = _to_policy(base)
    o = _to_policy(override)
    return McpServerPolicy(
        mode=o.mode if o.mode is not None else b.mode,
        allow=tuple(sorted(set(b.allow) | set(o.allow))),
        ask=tuple(sorted(set(b.ask) | set(o.ask))),
        deny=tuple(sorted(set(b.deny) | set(o.deny))),
    )


def _expand_mode_sets(
    mode: McpAccessMode,
    found: bool,
    cat: McpToolGroupEntry,
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    read = {str(t) for t in cat.read}
    write = {str(t) for t in cat.write}
    never = {str(t) for t in cat.never}
    match mode:
        case McpAccessMode.DENY:
            deny = tuple(sorted(read | write | never)) if found else ("*",)
            return (), (), deny
        case McpAccessMode.ASK:
            return (), tuple(sorted(read | write)), tuple(sorted(never))
        case McpAccessMode.READ_ONLY:
            return tuple(sorted(read)), tuple(sorted(write)), tuple(sorted(never))
        case McpAccessMode.FULL:
            return tuple(sorted(read | write)), (), tuple(sorted(never))
    assert_never(mode)


def _collect_server_warnings(
    srv: str,
    mode: McpAccessMode,
    rule: McpServerPolicy,
    found: bool,
    never_set: frozenset[str],
) -> list[str]:
    warnings: list[str] = []
    if not found:
        warnings.append(
            f"server '{srv}' is not in mcp-tool-groups.json; "
            f"using mode '{mode.value}' without implicit catalog tools"
        )
    for tool in sorted(str(t) for t in rule.allow):
        if tool in never_set:
            warnings.append(f"server '{srv}': never-allow tool '{tool}' remains denied")
    return warnings


def _apply_trust_gate(
    srv: str,
    raw_allow: tuple[str, ...],
    clean_ask: tuple[str, ...],
    *,
    trusted: bool,
) -> tuple[tuple[str, ...], tuple[str, ...], str | None]:
    if not trusted and raw_allow:
        warning = (
            f"untrusted policy suppressed auto-allow for server '{srv}'; "
            "pass --trust-policy to apply allow rules"
        )
        return (), tuple(sorted(set(clean_ask) | set(raw_allow))), warning
    return raw_allow, clean_ask, None


def _resolve_one_server(
    srv: str,
    mode: McpAccessMode,
    rule: McpServerPolicy,
    found: bool,
    cat: McpToolGroupEntry,
    *,
    trusted: bool,
) -> tuple[ResolvedServerPermissions, tuple[str, ...]]:
    never_set = frozenset(str(t) for t in cat.never)
    warnings = _collect_server_warnings(srv, mode, rule, found, never_set)
    mode_allow, mode_ask, mode_deny = _expand_mode_sets(mode, found, cat)

    ex_allow = {str(t) for t in rule.allow}
    ex_ask = {str(t) for t in rule.ask}
    ex_deny = {str(t) for t in rule.deny}

    final_deny = tuple(sorted(set(mode_deny) | ex_deny))
    deny_set = frozenset(final_deny)
    raw_ask = tuple(sorted((set(mode_ask) | ex_ask) - deny_set))
    raw_allow = tuple(sorted((set(mode_allow) | ex_allow) - deny_set - ex_ask))
    clean_ask = tuple(t for t in raw_ask if (t not in ex_allow) or (t in ex_ask))

    final_allow, final_ask, trust_warn = _apply_trust_gate(
        srv, raw_allow, clean_ask, trusted=trusted
    )
    if trust_warn is not None:
        warnings.append(trust_warn)

    resolved = ResolvedServerPermissions(
        server=srv,
        mode=mode,
        allow=final_allow,
        ask=final_ask,
        deny=final_deny,
    )
    return resolved, tuple(warnings)


def _resolve_default_mode(
    prov_default: McpAccessMode | None,
    base_default: McpAccessMode | None,
    preset_default: McpAccessMode | None,
) -> McpAccessMode:
    if prov_default is not None:
        return prov_default
    if base_default is not None:
        return base_default
    if preset_default is not None:
        return preset_default
    return McpAccessMode.ASK


def _lookup_provider_override(
    policy: McpPolicySpec,
    provider: McpTargetId | None,
) -> tuple[McpAccessMode | None, Mapping[McpServerKey, McpServerPolicyEntry]]:
    base_perm = policy.permissions
    if base_perm is None or provider is None:
        return None, pmap_empty()
    prov_perm = base_perm.providers.get(provider)
    if prov_perm is None:
        return None, pmap_empty()
    return prov_perm.default, prov_perm.servers


def _extract_permission_layers(
    policy: McpPolicySpec,
    catalog: McpToolGroupsCatalog,
    provider: McpTargetId | None,
    preset_override: McpPolicyPreset | None,
) -> tuple[
    McpAccessMode,
    Mapping[McpServerKey, McpAccessMode],
    Mapping[McpServerKey, McpServerPolicyEntry],
    Mapping[McpServerKey, McpServerPolicyEntry],
]:
    eff_preset = preset_override if preset_override is not None else policy.preset
    preset_def = catalog.presets[eff_preset] if eff_preset is not None else None
    base_perm = policy.permissions
    prov_default, prov_servers = _lookup_provider_override(policy, provider)
    default_mode = _resolve_default_mode(
        prov_default,
        base_perm.default if base_perm is not None else None,
        preset_def.default if preset_def is not None else None,
    )
    preset_servers: Mapping[McpServerKey, McpAccessMode] = (
        preset_def.servers if preset_def is not None else pmap_empty()
    )
    base_servers: Mapping[McpServerKey, McpServerPolicyEntry] = (
        base_perm.servers if base_perm is not None else pmap_empty()
    )
    return default_mode, preset_servers, base_servers, prov_servers


def resolve_mcp_permissions(
    policy: McpPolicySpec,
    servers: Sequence[str],
    catalog: McpToolGroupsCatalog,
    *,
    trusted: bool,
    provider: McpTargetId | None = None,
    preset_override: McpPolicyPreset | None = None,
) -> ResolvedMcpPermissions:
    """Resolve effective per-server allow/ask/deny lists with strict precedence and trust gate."""
    default_mode, preset_servers, base_servers, prov_servers = _extract_permission_layers(
        policy,
        catalog,
        provider,
        preset_override,
    )
    resolved_map: dict[str, ResolvedServerPermissions] = {}
    all_warnings: list[str] = []

    for srv in sorted(set(servers)):
        srv_key = RawMcpServerKey(srv)
        found, cat = catalog.lookup_server(srv)
        merged_rule = _merge_server_policies(base_servers.get(srv_key), prov_servers.get(srv_key))
        eff_mode = (
            merged_rule.mode
            if merged_rule.mode is not None
            else preset_servers.get(srv_key, default_mode)
        )
        res, warns = _resolve_one_server(
            srv,
            eff_mode,
            merged_rule,
            found,
            cat,
            trusted=trusted,
        )
        resolved_map[srv] = res
        all_warnings.extend(warns)

    return ResolvedMcpPermissions(
        servers=pmap_from(resolved_map),
        warnings=tuple(all_warnings),
    )


__all__ = [
    "ResolvedMcpPermissions",
    "ResolvedServerPermissions",
    "resolve_mcp_permissions",
]
