"""Encode and merge the four native hook configuration dialects."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import TypeGuard, assert_never

import tomlkit
from tomlkit.items import AoT, Array, InlineTable, String, Table

from artagon_eval_core.domain.capability import HookTargetRouting
from artagon_eval_core.plugins.hookspecs import HookContribution

type _Object = dict[str, object]
type _Events = dict[str, list[_Object]]
_DEFAULT_NAMESPACE = "harness-eval-trace"
_RESERVED_FIELDS = frozenset(
    {"type", "command", "event", "matcher", "hooks", "managed_by", "name", "description"}
)


def _is_object(value: object) -> TypeGuard[_Object]:
    # JSON object keys are strings by construction.
    return isinstance(value, dict)


def _is_array(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def _event_slug(event: str) -> str:
    name = re.sub(r"(?<!^)(?=[A-Z])", "-", event.removesuffix("Use")).lower()
    return f"eval-{name}"


def _encode_entry(
    routing: HookTargetRouting, item: HookContribution, include_managed_by: bool
) -> _Object:
    if routing.timeout_field in _RESERVED_FIELDS:
        msg = "hook timeout field overlaps a reserved field"
        raise ValueError(msg)
    entry: _Object = {"command": item.command, routing.timeout_field: item.timeout_seconds}
    if include_managed_by:
        entry["managed_by"] = item.managed_by
    return entry


def _with_matcher(entry: _Object, matcher: str | None) -> _Object:
    if matcher is not None:
        entry["matcher"] = matcher
    return entry


def _encode_json_event(
    routing: HookTargetRouting, item: HookContribution, include_managed_by: bool
) -> _Object:
    leaf = {"type": "command", **_encode_entry(routing, item, include_managed_by)}
    if routing.dialect == "nested_matcher_groups":
        return _with_matcher({"hooks": [leaf]}, item.matcher)
    if routing.dialect == "namespaced_lifecycle":
        leaf["name"] = item.name or _event_slug(item.event_name)
        leaf["description"] = item.description or f"Record {item.event_name} event"
        return leaf if item.matcher is None else {"matcher": item.matcher, "hooks": [leaf]}
    return _with_matcher(leaf, item.matcher)


def _namespace(routing: HookTargetRouting) -> str:
    return routing.namespace_key.default_value(_DEFAULT_NAMESPACE)


def _encode_groups(
    routing: HookTargetRouting, contributions: Sequence[HookContribution], managed: bool
) -> _Events:
    events: _Events = {}
    for item in contributions:
        events.setdefault(item.event_name, []).append(_encode_json_event(routing, item, managed))
    return events


def _encode_array(
    routing: HookTargetRouting, contributions: Sequence[HookContribution], managed: bool
) -> list[_Object]:
    return [
        _with_matcher(
            {"event": item.event_name, **_encode_entry(routing, item, managed)},
            item.matcher,
        )
        for item in contributions
    ]


def _encode_namespaces(
    routing: HookTargetRouting, contributions: Sequence[HookContribution], managed: bool
) -> _Object:
    namespaces: dict[str, _Events] = {}
    for item in contributions:
        key = item.namespace_key or _namespace(routing)
        namespaces.setdefault(key, {}).setdefault(item.event_name, []).append(
            _encode_json_event(routing, item, managed)
        )
    return {**namespaces}


def encode_hooks_for_routing(
    routing: HookTargetRouting,
    contributions: Sequence[HookContribution],
    *,
    include_managed_by: bool = False,
) -> _Object:
    """Encode hook metadata and commands using the declared wire dialect."""
    dialect = routing.dialect
    match dialect:
        case "event_array":
            return {"hooks": _encode_array(routing, contributions, include_managed_by)}
        case "nested_matcher_groups":
            return {"hooks": _encode_groups(routing, contributions, include_managed_by)}
        case "versioned_flat_map":
            return {
                "version": 1,
                "hooks": _encode_groups(routing, contributions, include_managed_by),
            }
        case "namespaced_lifecycle":
            return _encode_namespaces(routing, contributions, include_managed_by)
    assert_never(dialect)


def _owned(value: object, managed_by: str) -> bool:
    return _is_object(value) and value.get("managed_by") == managed_by


def _strip_group(entry: object, managed_by: str) -> tuple[object, ...]:
    if not _is_object(entry):
        return (entry,)
    hooks = entry.get("hooks")
    if not _is_array(hooks):
        return (entry,)
    kept = [row for row in hooks if not _owned(row, managed_by)]
    if kept == hooks:
        return (entry,)
    if kept or entry.keys() - {"hooks", "matcher"}:
        return ({**entry, "hooks": kept},)
    return ()


def _strip_owned(entries: list[object], managed_by: str) -> list[object]:
    return [
        row
        for entry in entries
        if not _owned(entry, managed_by)
        for row in _strip_group(entry, managed_by)
    ]


def _append_unique(retained: list[object], added: list[object], *, tagged: bool) -> list[object]:
    return [*retained, *(item for item in added if tagged or item not in retained)]


def _merge_arrays(
    existing: object, incoming: object, managed_by: str, tagged: bool
) -> list[object]:
    if not _is_array(existing) or not _is_array(incoming):
        msg = "hook entries must be arrays"
        raise ValueError(msg)
    return _append_unique(_strip_owned(existing, managed_by), incoming, tagged=tagged)


def _merge_events(existing: object, incoming: object, managed_by: str, tagged: bool) -> _Object:
    if not _is_object(existing) or not _is_object(incoming):
        msg = "hook events must be objects"
        raise ValueError(msg)
    merged: _Object = {}
    for name in existing.keys() | incoming.keys():
        prior = existing.get(name, [])
        if name not in incoming and not _is_array(prior):
            merged[name] = prior
            continue
        rows = _merge_arrays(prior, incoming.get(name, []), managed_by, tagged)
        if rows or prior == []:
            merged[name] = rows
    return merged


def _merge_namespaces(doc: _Object, incoming: _Object, managed_by: str, tagged: bool) -> None:
    for name in doc.keys() | incoming.keys():
        existing = doc.get(name, {})
        if _is_object(existing) or name in incoming:
            doc[name] = _merge_events(existing, incoming.get(name, {}), managed_by, tagged)


def _unique_keys(pairs: list[tuple[str, object]]) -> _Object:
    parsed = dict(pairs)
    if len(parsed) != len(pairs):
        msg = "hook JSON config contains duplicate keys"
        raise ValueError(msg)
    return parsed


def _merge_json(
    existing: str, routing: HookTargetRouting, incoming: _Object, managed_by: str, tagged: bool
) -> str:
    doc: object = json.loads(existing, object_pairs_hook=_unique_keys) if existing.strip() else {}
    if not _is_object(doc):
        msg = "hook JSON config root must be an object"
        raise ValueError(msg)
    if routing.dialect == "namespaced_lifecycle":
        _merge_namespaces(doc, incoming, managed_by, tagged)
    elif routing.dialect == "event_array":
        doc["hooks"] = _merge_arrays(doc.get("hooks", []), incoming["hooks"], managed_by, tagged)
    else:
        if routing.dialect == "versioned_flat_map":
            _ = doc.setdefault("version", incoming["version"])
        doc["hooks"] = _merge_events(doc.get("hooks", {}), incoming["hooks"], managed_by, tagged)
    return json.dumps(doc, indent=2, sort_keys=True, allow_nan=False) + "\n"


def _toml_row[T: (InlineTable, Table)](row: T, entry: _Object) -> T:
    for key, value in entry.items():
        if not isinstance(value, (str, int)):
            msg = "TOML hook entry fields must be strings or integers"
            raise TypeError(msg)
        _ = row.add(key, value)
    return row


def _toml_owned(row: object, managed_by: str) -> bool:
    if not isinstance(row, (Table, InlineTable)) or "managed_by" not in row:
        return False
    marker = row.item("managed_by")
    return isinstance(marker, String) and marker == managed_by


def _merge_toml_rows(
    rows: Array | AoT, entries: list[object], managed_by: str, tagged: bool
) -> None:
    for index in range(len(rows) - 1, -1, -1):
        row = rows[index] if isinstance(rows, AoT) else rows.item(index)
        if _toml_owned(row, managed_by):
            del rows[index]
    for entry in entries:
        _append_toml_row(rows, entry, tagged)


def _append_toml_row(rows: Array | AoT, entry: object, tagged: bool) -> None:
    if not _is_object(entry):
        msg = "TOML hook rows must be objects"
        raise TypeError(msg)
    if not tagged and entry in rows:
        return
    if isinstance(rows, AoT):
        rows.insert(len(rows), _toml_row(tomlkit.table(), entry))
    else:
        rows.insert(len(rows), _toml_row(tomlkit.inline_table(), entry))


def _merge_toml(existing: str, incoming: object, managed_by: str, tagged: bool) -> str:
    doc = tomlkit.parse(existing if existing.endswith("\n") else existing + "\n")
    rows = doc.item("hooks") if "hooks" in doc else None
    if rows is None:
        rows = tomlkit.aot()
        _ = doc.add("hooks", rows)
    if not isinstance(rows, (AoT, Array)) or not _is_array(incoming):
        msg = "TOML hook entries must be arrays"
        raise ValueError(msg)
    _merge_toml_rows(rows, incoming, managed_by, tagged)
    return tomlkit.dumps(doc)


def merge_hook_text(
    existing_text: str,
    routing: HookTargetRouting,
    contributions: Sequence[HookContribution],
    *,
    managed_by: str = "artagon-harness-eval",
    include_managed_by: bool = True,
) -> str:
    """Replace this owner's hooks while preserving other entries and settings."""
    if include_managed_by and any(item.managed_by != managed_by for item in contributions):
        msg = "hook contribution owner differs from merge owner"
        raise ValueError(msg)
    incoming = encode_hooks_for_routing(
        routing, contributions, include_managed_by=include_managed_by
    )
    if routing.format == "toml":
        if routing.dialect != "event_array":
            msg = "TOML hook routing requires event_array"
            raise ValueError(msg)
        return _merge_toml(existing_text, incoming["hooks"], managed_by, include_managed_by)
    return _merge_json(existing_text, routing, incoming, managed_by, include_managed_by)
