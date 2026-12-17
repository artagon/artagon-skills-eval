"""Pure Pydantic core-schema graph walker supporting zero-leak error projection."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Final, cast

type CoreSchemaNode = Mapping[str, object]

_WRAPPER_TYPES: Final[frozenset[str]] = frozenset(
    {
        "default",
        "definitions",
        "function-after",
        "function-before",
        "function-plain",
        "function-wrap",
        "model",
        "nullable",
    }
)


def as_mapping(value: object) -> CoreSchemaNode | None:
    """Narrow an arbitrary object to a CoreSchemaNode mapping."""
    if isinstance(value, Mapping):
        return cast("CoreSchemaNode", value)
    return None


def collect_definitions(node: object, defs: dict[str, CoreSchemaNode]) -> None:
    """Collect all named definition-ref targets from a core schema tree."""
    if isinstance(node, Mapping):
        mapping = cast("CoreSchemaNode", node)
        ref = mapping.get("ref")
        if isinstance(ref, str) and ref not in defs:
            defs[ref] = mapping
        for value in mapping.values():
            collect_definitions(value, defs)
    elif isinstance(node, (list, tuple)):
        for item in cast("Sequence[object]", node):
            collect_definitions(item, defs)


def _expand_composite(
    node: CoreSchemaNode,
    defs: Mapping[str, CoreSchemaNode],
    seen: set[int],
) -> list[CoreSchemaNode] | None:
    node_type = node.get("type")
    if node_type == "lax-or-strict":
        return _unwrap_node(node.get("lax_schema"), defs, seen) + _unwrap_node(
            node.get("strict_schema"), defs, seen
        )
    if node_type == "json-or-python":
        return _unwrap_node(node.get("json_schema"), defs, seen) + _unwrap_node(
            node.get("python_schema"), defs, seen
        )
    if node_type == "chain":
        steps = node.get("steps")
        if isinstance(steps, list):
            out: list[CoreSchemaNode] = []
            for step in cast("list[object]", steps):
                out.extend(_unwrap_node(step, defs, seen))
            return out
    return None


def _unwrap_node(
    raw: object,
    defs: Mapping[str, CoreSchemaNode],
    seen: set[int],
) -> list[CoreSchemaNode]:
    node = as_mapping(raw)
    if node is None or id(node) in seen:
        return []
    seen.add(id(node))
    node_type = node.get("type")
    if node_type == "definition-ref":
        ref = node.get("schema_ref")
        target = defs.get(ref) if isinstance(ref, str) else None
        return _unwrap_node(target, defs, seen) if target is not None else []
    if isinstance(node_type, str) and node_type in _WRAPPER_TYPES:
        return _unwrap_node(node.get("schema"), defs, seen)
    composite = _expand_composite(node, defs, seen)
    return composite if composite is not None else [node]


def unwrap_many(
    nodes: Sequence[object],
    defs: Mapping[str, CoreSchemaNode],
) -> list[CoreSchemaNode]:
    """Unwrap transparent schema wrappers into structural candidate nodes."""
    out: list[CoreSchemaNode] = []
    seen: set[int] = set()
    for raw in nodes:
        out.extend(_unwrap_node(raw, defs, seen))
    return out


def _single_str_path(entry: object) -> str | None:
    if isinstance(entry, list):
        parts = cast("list[object]", entry)
        if len(parts) == 1 and isinstance(parts[0], str):
            return parts[0]
    return None


def _extract_alias_choices(val_alias: object) -> tuple[str, ...]:
    if isinstance(val_alias, str):
        return (val_alias,)
    single = _single_str_path(val_alias)
    if single is not None:
        return (single,)
    if not isinstance(val_alias, list):
        return ()
    aliases: list[str] = []
    for choice in cast("list[object]", val_alias):
        found = _single_str_path(choice)
        if found is not None:
            aliases.append(found)
    return tuple(aliases)


def _match_field_in_one_node(
    fields: CoreSchemaNode,
    seg: str,
) -> tuple[str, object] | None:
    direct = as_mapping(fields.get(seg))
    if direct is not None:
        return seg, direct.get("schema")
    for fname, raw_finfo in fields.items():
        finfo = as_mapping(raw_finfo)
        if finfo is not None and seg in _extract_alias_choices(finfo.get("validation_alias")):
            return fname, finfo.get("schema")
    return None


def match_struct_field(
    struct_nodes: Sequence[CoreSchemaNode],
    seg: str,
) -> tuple[str | None, list[object]]:
    """Match a declared field name or static validation alias across struct nodes."""
    matched_name: str | None = None
    next_schemas: list[object] = []
    for node in struct_nodes:
        fields = as_mapping(node.get("fields"))
        if fields is None:
            continue
        found = _match_field_in_one_node(fields, seg)
        if found is not None:
            matched_name = matched_name or found[0]
            next_schemas.append(found[1])
    return matched_name, next_schemas


def _has_literal_choice(fschema: CoreSchemaNode, tag: str) -> bool:
    expected = fschema.get("expected")
    return fschema.get("type") == "literal" and isinstance(expected, list) and tag in expected


def _branch_declares_literal_tag(
    branch: object,
    disc_field: str,
    tag: str,
    defs: Mapping[str, CoreSchemaNode],
) -> bool:
    for node in unwrap_many([branch], defs):
        fields = as_mapping(node.get("fields"))
        finfo = as_mapping(fields.get(disc_field)) if fields is not None else None
        if finfo is None:
            continue
        if any(_has_literal_choice(fs, tag) for fs in unwrap_many([finfo.get("schema")], defs)):
            return True
    return False


def step_tagged_unions(
    tagged_nodes: Sequence[CoreSchemaNode],
    seg: object,
    defs: Mapping[str, CoreSchemaNode],
) -> tuple[str, list[object]]:
    """Emit a tagged-union segment only when declared as a Literal choice; else '<variant>'."""
    if not isinstance(seg, str):
        return "<variant>", []
    next_schemas: list[object] = []
    for node in tagged_nodes:
        disc = node.get("discriminator")
        choices = as_mapping(node.get("choices"))
        if isinstance(disc, str) and choices is not None and seg in choices:
            branch = choices[seg]
            if _branch_declares_literal_tag(branch, disc, seg, defs):
                next_schemas.append(branch)
    return (seg, next_schemas) if next_schemas else ("<variant>", [])


def _tuple_element_schema(node: CoreSchemaNode, idx: int) -> object | None:
    items = node.get("items_schema")
    if not isinstance(items, list) or not items:
        return None
    item_list = cast("list[object]", items)
    variadic = node.get("variadic_item_index")
    if isinstance(variadic, int) and 0 <= variadic < len(item_list):
        return item_list[idx if idx < variadic else variadic]
    return item_list[idx] if 0 <= idx < len(item_list) else None


def step_sequence_nodes(seq_nodes: Sequence[CoreSchemaNode], idx: int) -> list[object]:
    """Return candidate element schemas for a sequence index."""
    next_schemas: list[object] = []
    for node in seq_nodes:
        if node.get("type") in ("list", "set", "frozenset"):
            next_schemas.append(node.get("items_schema"))
            continue
        elem = _tuple_element_schema(node, idx)
        if elem is not None:
            next_schemas.append(elem)
    return next_schemas


def step_unions(union_nodes: Sequence[CoreSchemaNode]) -> list[object]:
    """Collect all branch schemas from untagged union nodes."""
    next_schemas: list[object] = []
    for node in union_nodes:
        choices = node.get("choices")
        if not isinstance(choices, list):
            continue
        for entry in cast("list[object]", choices):
            if isinstance(entry, tuple):
                tup = cast("tuple[object, ...]", entry)
                if tup:
                    next_schemas.append(tup[0])
            else:
                next_schemas.append(entry)
    return next_schemas


__all__ = [
    "CoreSchemaNode",
    "as_mapping",
    "collect_definitions",
    "match_struct_field",
    "step_sequence_nodes",
    "step_tagged_unions",
    "step_unions",
    "unwrap_many",
]
