"""Schema-walking public ValidationError projector with zero raw message or key leaks."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Final, cast

from pydantic import BaseModel, ValidationError

from artagon_agent_gen.domain._schema_walk import (
    CoreSchemaNode,
    collect_definitions,
    match_struct_field,
    step_sequence_nodes,
    step_tagged_unions,
    step_unions,
    unwrap_many,
)
from artagon_agent_gen.domain.collections import JsonValue, PersistentMap, pmap_from

VALIDATION_REASON_MAP: Final[Mapping[str, str]] = MappingProxyType(
    {
        "assertion_error": "invalid_value",
        "bool_parsing": "invalid_boolean",
        "bool_type": "invalid_boolean",
        "dict_type": "invalid_mapping",
        "enum": "invalid_enum_value",
        "extra_forbidden": "unknown_field",
        "finite_number": "non_finite_number",
        "float_parsing": "invalid_number",
        "float_type": "invalid_number",
        "frozen_field": "immutable_field",
        "frozen_instance": "immutable_model",
        "greater_than": "value_out_of_range",
        "greater_than_equal": "value_out_of_range",
        "int_from_float": "invalid_integer",
        "int_parsing": "invalid_integer",
        "int_type": "invalid_integer",
        "json_invalid": "invalid_json",
        "json_type": "invalid_json",
        "less_than": "value_out_of_range",
        "less_than_equal": "value_out_of_range",
        "list_type": "invalid_sequence",
        "literal_error": "invalid_literal",
        "mapping_type": "invalid_mapping",
        "missing": "missing_field",
        "model_attributes_type": "invalid_object",
        "model_type": "invalid_object",
        "none_required": "must_be_null",
        "set_type": "invalid_set",
        "string_pattern_mismatch": "invalid_format",
        "string_too_long": "string_too_long",
        "string_too_short": "string_too_short",
        "string_type": "invalid_string",
        "too_long": "collection_too_long",
        "too_short": "collection_too_short",
        "tuple_type": "invalid_sequence",
        "union_tag_invalid": "invalid_variant_tag",
        "union_tag_not_found": "missing_variant_tag",
        "url_parsing": "invalid_url",
        "url_scheme": "invalid_url_scheme",
        "value_error": "invalid_value",
    }
)


def _nodes_of_type(
    nodes: Sequence[CoreSchemaNode],
    types: frozenset[str],
) -> list[CoreSchemaNode]:
    return [n for n in nodes if isinstance(n.get("type"), str) and n.get("type") in types]


def _step_struct_or_seq(
    nodes: Sequence[CoreSchemaNode],
    seg: object,
    *,
    err_type: str,
    is_last: bool,
) -> tuple[str | int | None, list[object]]:
    struct_nodes = _nodes_of_type(nodes, frozenset({"model-fields", "typed-dict"}))
    if struct_nodes and isinstance(seg, str):
        matched, next_s = match_struct_field(struct_nodes, seg)
        if matched is not None:
            return matched, next_s
        if err_type == "extra_forbidden" and is_last:
            return "<extra>", []
        return None, []
    seq_nodes = _nodes_of_type(nodes, frozenset({"list", "tuple", "set", "frozenset"}))
    if seq_nodes and isinstance(seg, int) and not isinstance(seg, bool):
        return seg, step_sequence_nodes(seq_nodes, seg)
    return None, []


def _step_one_segment(
    nodes: Sequence[CoreSchemaNode],
    seg: object,
    *,
    err_type: str,
    is_last: bool,
    defs: Mapping[str, CoreSchemaNode],
) -> tuple[str | int | None, list[object], bool]:
    dict_nodes = _nodes_of_type(nodes, frozenset({"dict"}))
    if dict_nodes:
        return "<key>", [n.get("values_schema") for n in dict_nodes], True
    tagged_nodes = _nodes_of_type(nodes, frozenset({"tagged-union"}))
    if tagged_nodes:
        tagged_emitted, tagged_next = step_tagged_unions(tagged_nodes, seg, defs)
        return tagged_emitted, tagged_next, False
    union_nodes = _nodes_of_type(nodes, frozenset({"union"}))
    if union_nodes:
        return "<variant>", step_unions(union_nodes), False
    struct_emitted, struct_next = _step_struct_or_seq(
        nodes, seg, err_type=err_type, is_last=is_last
    )
    return struct_emitted, struct_next, False


def _project_loc(
    raw_loc: Sequence[object],
    root_schema: CoreSchemaNode,
    defs: Mapping[str, CoreSchemaNode],
    *,
    err_type: str,
) -> list[str | int]:
    safe_loc: list[str | int] = []
    nodes = unwrap_many([root_schema], defs)
    idx = 0
    total = len(raw_loc)
    while idx < total and nodes:
        emitted, next_raw, was_dict = _step_one_segment(
            nodes,
            raw_loc[idx],
            err_type=err_type,
            is_last=(idx == total - 1),
            defs=defs,
        )
        if emitted is None:
            break
        safe_loc.append(emitted)
        idx += 1
        if was_dict and idx < total and raw_loc[idx] == "[key]":
            break
        nodes = unwrap_many(next_raw, defs)
    return safe_loc


def public_validation_errors(
    exc: ValidationError,
    model_cls: type[BaseModel],
) -> list[dict[str, object]]:
    """Project a Pydantic ValidationError safely against model_cls.__pydantic_core_schema__.

    Guarantees:
    - Never emits err['msg'], err['input'], err['ctx'], or err['url'].
    - Maps err['type'] through closed static VALIDATION_REASON_MAP (fallback 'invalid_value').
    - Masks ALL dict/PersistentMap keys as '<key>', undeclared union tags as '<variant>',
      and extra_forbidden keys as '<extra>'.
    """
    root_schema = cast("CoreSchemaNode", model_cls.__pydantic_core_schema__)
    defs: dict[str, CoreSchemaNode] = {}
    collect_definitions(root_schema, defs)
    raw_errors = exc.errors(include_url=False, include_input=False, include_context=False)
    projected: list[dict[str, object]] = []
    for err in raw_errors:
        raw_type = str(err.get("type", "validation_error"))
        safe_type = raw_type if raw_type in VALIDATION_REASON_MAP else "validation_error"
        reason = VALIDATION_REASON_MAP.get(raw_type, "invalid_value")
        loc_seq = cast("Sequence[object]", err.get("loc", ()))
        safe_loc = _project_loc(loc_seq, root_schema, defs, err_type=raw_type)
        projected.append({"loc": safe_loc, "type": safe_type, "reason": reason})
    return projected


def validation_error_details(
    exc: ValidationError,
    model_cls: type[BaseModel],
) -> PersistentMap[str, JsonValue]:
    """Build an immutable JsonValue details mapping suitable for DomainError.details."""
    raw_items = public_validation_errors(exc, model_cls)
    entries: list[JsonValue] = []
    for item in raw_items:
        loc_list = cast("list[str | int]", item["loc"])
        loc_tuple: tuple[JsonValue, ...] = tuple(loc_list)
        entries.append(
            pmap_from(
                {
                    "loc": loc_tuple,
                    "type": str(item["type"]),
                    "reason": str(item["reason"]),
                }
            )
        )
    return pmap_from({"errors": tuple(entries)})


__all__ = [
    "VALIDATION_REASON_MAP",
    "public_validation_errors",
    "validation_error_details",
]
