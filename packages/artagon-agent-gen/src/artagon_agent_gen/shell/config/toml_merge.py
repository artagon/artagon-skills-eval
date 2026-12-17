"""Structural tomlkit AST table merger for OwnedTomlTables with tomllib verification."""

from __future__ import annotations

import math
import tomllib
from collections.abc import Mapping
from typing import cast

import tomlkit
from tomlkit.container import OutOfOrderTableProxy
from tomlkit.exceptions import TOMLKitError
from tomlkit.items import Comment, Table
from tomlkit.toml_document import TOMLDocument

from artagon_agent_gen.domain.config.strategy import OwnedTomlTables
from artagon_agent_gen.shell.config._toml_ast import (
    assert_no_smuggled_markers,
    build_managed_server_table,
    collect_rescued_comments,
    container_has_entries,
    ownership_error,
    validate_prefix_table_structure,
)


def _decode_existing_toml(existing_bytes: bytes | None) -> str:
    if existing_bytes is None or not existing_bytes.strip():
        return ""
    try:
        text = existing_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ownership_error("Existing TOML config file is not valid UTF-8") from exc
    if "\r" in text:
        raise ownership_error("Existing TOML config file contains forbidden CR/CRLF newlines")
    return text


def _parse_tomllib_strict(text: str) -> dict[str, object]:
    if not text.strip():
        return {}
    try:
        return cast("dict[str, object]", tomllib.loads(text))
    except tomllib.TOMLDecodeError as exc:
        raise ownership_error("Invalid TOML syntax") from exc


def _parse_tomlkit_strict(text: str) -> TOMLDocument:
    if not text.strip():
        return tomlkit.document()
    try:
        return tomlkit.parse(text)
    except TOMLKitError as exc:
        raise ownership_error("Invalid TOML document syntax") from exc


def _floats_equal(left: float, right: float) -> bool:
    if math.isnan(left) or math.isnan(right):
        return math.isnan(left) and math.isnan(right)
    return left == right and math.copysign(1.0, left) == math.copysign(1.0, right)


def _tables_equal(left: dict[object, object], right: dict[object, object]) -> bool:
    return left.keys() == right.keys() and all(
        _toml_values_equal(left[key], right[key]) for key in left
    )


def _arrays_equal(left: list[object], right: list[object]) -> bool:
    return len(left) == len(right) and all(
        _toml_values_equal(a, b) for a, b in zip(left, right, strict=True)
    )


def _toml_values_equal(left: object, right: object) -> bool:
    """Compare parsed TOML values: NaN == NaN, signed zeros differ, exact types (bool != int)."""
    if type(left) is not type(right):
        return False
    if isinstance(left, float):
        return _floats_equal(left, cast("float", right))
    if isinstance(left, dict):
        return _tables_equal(
            cast("dict[object, object]", left), cast("dict[object, object]", right)
        )
    if isinstance(left, list):
        return _arrays_equal(cast("list[object]", left), cast("list[object]", right))
    return left == right


def _strip_managed_from_parsed(
    parsed: Mapping[str, object],
    table_prefix: str,
    managed_names: frozenset[str],
) -> dict[str, object]:
    """Return a deep-enough copy of parsed TOML containing ONLY unmanaged tables/keys."""
    result: dict[str, object] = {}
    for key, val in parsed.items():
        if key != table_prefix:
            result[key] = val
            continue
        if isinstance(val, Mapping):
            sub = cast("Mapping[str, object]", val)
            remaining = {k: v for k, v in sub.items() if k not in managed_names}
            if remaining:
                result[key] = remaining
    return result


def _validate_managed_payload_keys(
    managed_tables_data: Mapping[str, Mapping[str, object]],
    strategy: OwnedTomlTables,
) -> frozenset[str]:
    declared = frozenset(str(name) for name in strategy.managed_tables)
    provided = frozenset(managed_tables_data.keys())
    if declared:
        unexpected = provided - declared
        if unexpected:
            raise ownership_error(
                "Managed TOML payload contains server outside strategy.managed_tables"
            )
        return declared
    return provided


def _remove_managed_servers(
    doc: TOMLDocument,
    prefix_node: Table | OutOfOrderTableProxy | None,
    table_prefix: str,
    managed_names: frozenset[str],
) -> None:
    if prefix_node is None:
        return
    rescued: list[Comment] = []
    for srv_name in sorted(managed_names):
        if srv_name in prefix_node:
            rescued.extend(collect_rescued_comments(prefix_node, srv_name))
            del prefix_node[srv_name]
    if not container_has_entries(prefix_node):
        del doc[table_prefix]
    for comment in rescued:
        _ = doc.add(comment)


def _insert_managed_servers(
    doc: TOMLDocument,
    table_prefix: str,
    managed_tables_data: Mapping[str, Mapping[str, object]],
) -> TOMLDocument:
    if not managed_tables_data:
        return doc
    if table_prefix in doc:
        target_prefix = cast("Table | OutOfOrderTableProxy", doc[table_prefix])
        for srv_name in sorted(managed_tables_data):
            tbl = build_managed_server_table(managed_tables_data[srv_name])
            target_prefix[srv_name] = tbl
        return doc
    super_tbl = tomlkit.table(is_super_table=True)
    for srv_name in sorted(managed_tables_data):
        _ = super_tbl.add(srv_name, build_managed_server_table(managed_tables_data[srv_name]))
    if doc.as_string().strip():
        if not doc.as_string().endswith("\n\n"):
            _ = doc.add(tomlkit.nl())
        _ = doc.add(table_prefix, super_tbl)
        return doc
    fresh = tomlkit.document()
    _ = fresh.add(table_prefix, super_tbl)
    return fresh


def _normalize_toml_output(raw_text: str) -> str:
    if "\r" in raw_text:
        raise ownership_error("Rendered TOML output contains forbidden CR line endings")
    stripped = raw_text.rstrip("\n")
    return (stripped + "\n") if stripped else ""


def validate_existing_toml_ownership(
    existing_bytes: bytes | None,
    strategy: OwnedTomlTables,
) -> dict[str, object]:
    """Parse and validate existing TOML bytes for structural ownership without mutating."""
    existing_text = _decode_existing_toml(existing_bytes)
    parsed = _parse_tomllib_strict(existing_text)
    doc = _parse_tomlkit_strict(existing_text)
    assert_no_smuggled_markers(doc)
    managed_names = frozenset(str(name) for name in strategy.managed_tables)
    _ = validate_prefix_table_structure(doc, strategy.table_prefix, managed_names)
    return parsed


def apply_owned_toml_tables(
    existing_bytes: bytes | None,
    managed_tables_data: Mapping[str, Mapping[str, object]],
    strategy: OwnedTomlTables,
) -> bytes:
    """Structurally merge [mcp_servers.<managed>] tables via tomlkit AST with tomllib proof.

    Guarantees:
    - Owns managed server tables and their .tools/.env subtables purely by AST key path.
    - Rejects legacy marker lines smuggled in strings/non-top-level nodes and ambiguous
      unmanaged trailing keys inside managed tables (ExitCode.IO_CONFIG).
    - Re-parses result with tomllib.loads and asserts exact equality on every unmanaged table/key.
    """
    managed_names = _validate_managed_payload_keys(managed_tables_data, strategy)
    existing_text = _decode_existing_toml(existing_bytes)
    before_parsed = _parse_tomllib_strict(existing_text)
    before_unmanaged = _strip_managed_from_parsed(
        before_parsed, strategy.table_prefix, managed_names
    )

    doc = _parse_tomlkit_strict(existing_text)
    assert_no_smuggled_markers(doc)
    prefix_node = validate_prefix_table_structure(doc, strategy.table_prefix, managed_names)

    _remove_managed_servers(doc, prefix_node, strategy.table_prefix, managed_names)
    doc = _insert_managed_servers(doc, strategy.table_prefix, managed_tables_data)

    rendered_text = _normalize_toml_output(doc.as_string())
    after_parsed = _parse_tomllib_strict(rendered_text)
    after_unmanaged = _strip_managed_from_parsed(after_parsed, strategy.table_prefix, managed_names)
    if not _toml_values_equal(before_unmanaged, after_unmanaged):
        raise ownership_error(
            "Post-merge TOML verification failed: unmanaged keys or tables diverged"
        )
    return rendered_text.encode("utf-8")


__all__ = [
    "apply_owned_toml_tables",
    "validate_existing_toml_ownership",
]
