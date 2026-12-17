"""Wire payload builders for Antigravity named-group JSON, Grok JSON, and Kimi TOML hooks."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, cast

import tomlkit
from tomlkit.items import AoT, InlineTable, Table
from tomlkit.toml_document import TOMLDocument

from artagon_agent_gen.domain.harnesses.capabilities import JsonNamedGroupsHookCaps
from artagon_agent_gen.domain.hooks.models import CommandHook
from artagon_agent_gen.domain.hooks.projector import ProjectedHookRule
from artagon_agent_gen.shell.hooks._wire import (
    build_claude_handler,
    build_claude_hooks_payload,
    fold_command_string,
    format_secret_dict,
    matcher_groups_list,
)


class _TomlTableAdder(Protocol):
    def add(self, key: str, item: object) -> object: ...


class _TomlInlineAppender(Protocol):
    def append(self, key: str, value: object) -> object: ...


class _TomlAotAppender(Protocol):
    def append(self, item: Table) -> object: ...


def _to_camel_case_event(wire_event: str) -> str:
    return wire_event[0].lower() + wire_event[1:] if wire_event else wire_event


def _build_antigravity_group_body(
    projected_rules: Sequence[ProjectedHookRule],
    caps: JsonNamedGroupsHookCaps,
) -> dict[str, list[dict[str, object]]]:
    flat_set = set(caps.flat_array_events)
    flat_events: dict[str, list[dict[str, object]]] = {}
    grouped_events: dict[str, dict[str | None, list[dict[str, object]]]] = {}
    for proj in projected_rules:
        handler_obj = build_claude_handler(proj)
        camel_key = _to_camel_case_event(proj.wire_event)
        if proj.wire_event in flat_set:
            flat_events.setdefault(camel_key, []).append(handler_obj)
        else:
            grouped_events.setdefault(camel_key, {}).setdefault(proj.rule.matcher, []).append(
                handler_obj
            )
    combined: dict[str, list[dict[str, object]]] = dict(flat_events)
    for event_key, matcher_map in grouped_events.items():
        combined[event_key] = matcher_groups_list(matcher_map)
    return {key: combined[key] for key in sorted(combined)}


def build_antigravity_hooks_payload(
    named_groups: Sequence[tuple[str, Sequence[ProjectedHookRule]]],
    caps: JsonNamedGroupsHookCaps,
) -> dict[str, object]:
    """Build Antigravity root `hooks.json` with camelCase event keys inside named groups."""
    return {
        group_name: _build_antigravity_group_body(rules, caps) for group_name, rules in named_groups
    }


def build_grok_hooks_payload(
    projected_rules: Sequence[ProjectedHookRule],
    *,
    description: str | None = None,
) -> dict[str, object]:
    """Build Grok Build `grok/hooks.json` payload (Claude-compatible grouped JSON)."""
    return build_claude_hooks_payload(projected_rules, description=description)


def _build_kimi_hook_table(projected: ProjectedHookRule, handler: CommandHook) -> Table:
    tbl: Table = tomlkit.table()
    adder = cast("_TomlTableAdder", tbl)
    _ = adder.add("event", projected.wire_event)
    if projected.rule.matcher is not None:
        _ = adder.add("matcher", projected.rule.matcher)
    _ = adder.add(
        "command",
        fold_command_string(
            handler, projected.effective_command, wrapped=projected.fail_closed_wrapped
        ),
    )
    if handler.cwd is not None:
        _ = adder.add("cwd", str(handler.cwd))
    if projected.rule.timeout_sec is not None:
        _ = adder.add("timeout", projected.rule.timeout_sec)
    if handler.env:
        inline: InlineTable = tomlkit.inline_table()
        appender = cast("_TomlInlineAppender", inline)
        env_map = format_secret_dict(handler.env)
        for key in sorted(env_map):
            _ = appender.append(key, env_map[key])
        _ = adder.add("env", inline)
    return tbl


def render_kimi_hooks_toml(projected_rules: Sequence[ProjectedHookRule]) -> str:
    """Render Kimi Code `kimi/hooks.toml` `[[hooks]]` array-of-tables using tomlkit."""
    if not projected_rules:
        return "\n"
    doc: TOMLDocument = tomlkit.document()
    hooks_aot: AoT = tomlkit.aot()
    aot_appender = cast("_TomlAotAppender", hooks_aot)
    for proj in projected_rules:
        if isinstance(proj.rule.handler, CommandHook):
            _ = aot_appender.append(_build_kimi_hook_table(proj, proj.rule.handler))
    _ = cast("_TomlTableAdder", doc).add("hooks", hooks_aot)
    rendered = tomlkit.dumps(doc)
    return rendered if rendered.endswith("\n") else rendered + "\n"


__all__ = [
    "build_antigravity_hooks_payload",
    "build_grok_hooks_payload",
    "render_kimi_hooks_toml",
]
