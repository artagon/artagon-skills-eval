"""Additive merge helpers for Claude Code .claude/settings[.local].json files."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Final, Literal, cast

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.mcp.permissions import ResolvedMcpPermissions
from artagon_agent_gen.shims.parsing import DuplicateJsonKeyError, loads_json_unique_keys

_CLAUDE_AUTO_ENABLE_EXCLUDED: Final[frozenset[str]] = frozenset(
    {"agent-mail", "codex-agent", "claude-agent"}
)


def _str_list(raw: object) -> list[str]:
    if not isinstance(raw, list):
        return []
    seq = cast("list[object]", raw)
    return [item for item in seq if isinstance(item, str)]


def _uniq_order(items: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _is_managed_claude_rule(rule: str, managed_servers: frozenset[str]) -> bool:
    return any(rule.startswith(f"mcp__{srv}__") for srv in managed_servers)


def _is_manually_denied(final_deny: frozenset[str], srv: str, tool: str) -> bool:
    return (
        f"mcp__{srv}__{tool}" in final_deny
        or f"mcp__{srv}__*" in final_deny
        or "mcp__*" in final_deny
        or "*" in final_deny
    )


def _collect_claude_rules(
    resolved: ResolvedMcpPermissions,
    managed_servers: frozenset[str],
    attr: Literal["allow", "ask", "deny"],
    *,
    deny_filter: frozenset[str] | None = None,
) -> list[str]:
    rules: set[str] = set()
    for srv in sorted(managed_servers):
        entry = resolved.servers[srv]
        tools = entry.allow if attr == "allow" else (entry.ask if attr == "ask" else entry.deny)
        for tool in tools:
            if deny_filter is not None and _is_manually_denied(deny_filter, srv, tool):
                continue
            rules.add(f"mcp__{srv}__{tool}")
    return sorted(rules)


def _merge_claude_permissions_block(
    orig_perms: Mapping[str, object],
    resolved: ResolvedMcpPermissions,
) -> dict[str, object]:
    managed_servers = frozenset(resolved.servers.keys())
    keep_allow = [
        r
        for r in _str_list(orig_perms.get("allow"))
        if not _is_managed_claude_rule(r, managed_servers)
    ]
    keep_ask = [
        r
        for r in _str_list(orig_perms.get("ask"))
        if not _is_managed_claude_rule(r, managed_servers)
    ]
    manual_deny = _str_list(orig_perms.get("deny"))

    gen_deny = _collect_claude_rules(resolved, managed_servers, "deny")
    final_deny = _uniq_order(manual_deny + gen_deny)
    deny_set = frozenset(final_deny)

    final_allow = _uniq_order(
        keep_allow + _collect_claude_rules(resolved, managed_servers, "allow", deny_filter=deny_set)
    )
    final_ask = _uniq_order(
        keep_ask + _collect_claude_rules(resolved, managed_servers, "ask", deny_filter=deny_set)
    )

    next_perms: dict[str, object] = dict(orig_perms)
    for key, values in (("allow", final_allow), ("ask", final_ask), ("deny", final_deny)):
        if values or key in orig_perms:
            next_perms[key] = values
    return next_perms


def _merge_enabled_servers(
    existing: Mapping[str, object],
    enabled_servers: tuple[str, ...],
    rel_path: str,
) -> tuple[list[str], list[str]]:
    disabled_set = frozenset(_str_list(existing.get("disabledMcpjsonServers")))
    orig_enabled = _str_list(existing.get("enabledMcpjsonServers"))
    allowed_enabled: list[str] = []
    warnings: list[str] = []
    for srv in enabled_servers:
        if srv in _CLAUDE_AUTO_ENABLE_EXCLUDED:
            continue
        if srv in disabled_set:
            warnings.append(
                f"{rel_path}: keeping '{srv}' out of enabledMcpjsonServers "
                "because it is listed in disabledMcpjsonServers"
            )
            continue
        allowed_enabled.append(srv)
    return _uniq_order(orig_enabled + allowed_enabled), warnings


def merge_claude_settings_doc(
    existing: Mapping[str, object],
    resolved: ResolvedMcpPermissions,
    *,
    shared: bool,
    enabled_servers: tuple[str, ...] = (),
    rel_path: str = ".claude/settings.local.json",
) -> tuple[dict[str, object], tuple[str, ...]]:
    """Additively merge MCP permissions (and enabledMcpjsonServers when local) into settings."""
    raw_perms = existing.get("permissions")
    orig_perms: Mapping[str, object] = (
        cast("Mapping[str, object]", raw_perms) if isinstance(raw_perms, Mapping) else {}
    )
    next_perms = _merge_claude_permissions_block(orig_perms, resolved)

    merged: dict[str, object] = dict(existing)
    if next_perms or "permissions" in existing:
        merged["permissions"] = next_perms

    warnings: list[str] = []
    if not shared:
        final_enabled, enabled_warnings = _merge_enabled_servers(
            existing, enabled_servers, rel_path
        )
        warnings.extend(enabled_warnings)
        if final_enabled or "enabledMcpjsonServers" in existing:
            merged["enabledMcpjsonServers"] = final_enabled
    return merged, tuple(warnings)


def parse_existing_claude_settings(raw_bytes: bytes | None) -> dict[str, object]:
    """Parse existing Claude settings JSON bytes strictly or return an empty object."""
    if raw_bytes is None or not raw_bytes.strip():
        return {}
    try:
        parsed = loads_json_unique_keys(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, DuplicateJsonKeyError, ValueError, json.JSONDecodeError) as exc:
        raise DomainError(
            "Existing Claude settings JSON is malformed",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.IO_CONFIG_ERROR,
        ) from exc
    if not isinstance(parsed, dict):
        raise DomainError(
            "Existing Claude settings root must be a JSON object",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.IO_CONFIG_ERROR,
        )
    return cast("dict[str, object]", parsed)


__all__ = [
    "merge_claude_settings_doc",
    "parse_existing_claude_settings",
]
