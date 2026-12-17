"""Structural tomlkit AST validation, smuggling guards, and table builders for OwnedTomlTables."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Final, cast

import tomlkit
from tomlkit.container import Container, OutOfOrderTableProxy
from tomlkit.items import (
    AoT,
    Array,
    Comment,
    InlineTable,
    Item,
    Key,
    String,
    Table,
    Whitespace,
)
from tomlkit.toml_document import TOMLDocument

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode

LEGACY_MARKER_SUBSTRINGS: Final[tuple[str, ...]] = (
    "# BEGIN ARTAGON MCP PERMISSIONS",
    "# END ARTAGON MCP PERMISSIONS",
)

MANAGED_SERVER_SCHEMA_KEYS: Final[frozenset[str]] = frozenset(
    {
        "command",
        "args",
        "env",
        "env_vars",
        "cwd",
        "experimental_environment",
        "url",
        "auth",
        "bearer_token_env_var",
        "http_headers",
        "env_http_headers",
        "enabled",
        "required",
        "startup_timeout_sec",
        "tool_timeout_sec",
        "enabled_tools",
        "disabled_tools",
        "default_tools_approval_mode",
        "tools",
    }
)

MANAGED_TOOL_SCHEMA_KEYS: Final[frozenset[str]] = frozenset({"approval_mode"})


def ownership_error(message: str) -> DomainError:
    """Create a fail-closed DomainError for structural TOML ownership violations."""
    return DomainError(
        message,
        exit_code=ExitCode.IO_CONFIG,
        reason_code=ReasonCode.TOML_OWNERSHIP_ERROR,
    )


def _contains_legacy_marker(text: str) -> bool:
    return any(marker in text for marker in LEGACY_MARKER_SUBSTRINGS)


def _scan_item_for_smuggled_markers(item: object, *, top_level: bool) -> None:
    if isinstance(item, String):
        if _contains_legacy_marker(str(item)):
            raise ownership_error(
                "Legacy MCP permission marker smuggled inside TOML string literal"
            )
        return
    if isinstance(item, Comment):
        if not top_level and _contains_legacy_marker(item.as_string()):
            raise ownership_error(
                "Legacy MCP permission marker forbidden inside non-top-level TOML table"
            )
        return
    if isinstance(item, (Table, InlineTable)):
        _scan_body_for_smuggled_markers(item.value.body, top_level=False)
        return
    if isinstance(item, (Array, AoT)):
        seq = cast("Sequence[object]", item)
        for elem in seq:
            _scan_item_for_smuggled_markers(elem, top_level=False)


def _scan_body_for_smuggled_markers(
    body: Sequence[tuple[Key | None, Item]],
    *,
    top_level: bool,
) -> None:
    for _, item in body:
        _scan_item_for_smuggled_markers(item, top_level=top_level)


def assert_no_smuggled_markers(doc: TOMLDocument) -> None:
    """Reject legacy marker lines smuggled inside strings or non-top-level TOML nodes."""
    _scan_body_for_smuggled_markers(doc.body, top_level=True)


def _check_not_dotted_in_body(
    body: Sequence[tuple[Key | None, Item]],
    target_key: str,
) -> None:
    for key, _ in body:
        if key is not None and key.key == target_key and key.is_dotted():
            raise ownership_error(
                "Managed TOML table must use explicit [table] headers, not dotted keys"
            )


def _toml_child(node: Mapping[str, object], key: str) -> object:
    """Return ``node[key]`` typed as ``object`` (tomlkit annotates ``__getitem__`` as Any)."""
    return node[key]


def _validate_managed_tool_table(tool_node: object) -> None:
    if not isinstance(tool_node, (Table, OutOfOrderTableProxy)):
        raise ownership_error("Managed MCP tool entry must be a TOML table")
    for key in tool_node:
        if str(key) not in MANAGED_TOOL_SCHEMA_KEYS:
            raise ownership_error(
                "Ambiguous unmanaged trailing key found inside managed MCP tool table"
            )


def _validate_managed_tools_container(tools_node: object) -> None:
    if not isinstance(tools_node, (Table, OutOfOrderTableProxy)):
        raise ownership_error("Managed MCP server tools section must be a TOML table")
    for tool_key in tools_node:
        _validate_managed_tool_table(_toml_child(tools_node, tool_key))


def validate_managed_server_node(srv_node: object) -> None:
    """Validate an existing [mcp_servers.<managed>] node has no ambiguous trailing keys."""
    if isinstance(srv_node, InlineTable) or not isinstance(srv_node, (Table, OutOfOrderTableProxy)):
        raise ownership_error("Managed MCP server entry must be a standard TOML table")
    for key in srv_node:
        key_str = str(key)
        if key_str not in MANAGED_SERVER_SCHEMA_KEYS:
            raise ownership_error(
                "Ambiguous unmanaged trailing key found inside managed MCP server table"
            )
        if key_str == "tools":
            _validate_managed_tools_container(_toml_child(srv_node, key))


def validate_prefix_table_structure(
    doc: TOMLDocument,
    table_prefix: str,
    managed_names: frozenset[str],
) -> Table | OutOfOrderTableProxy | None:
    """Validate top-level [mcp_servers] and all managed server AST subtrees."""
    if table_prefix not in doc:
        return None
    _check_not_dotted_in_body(doc.body, table_prefix)
    prefix_node = _toml_child(doc, table_prefix)
    if isinstance(prefix_node, InlineTable) or not isinstance(
        prefix_node, (Table, OutOfOrderTableProxy)
    ):
        raise ownership_error("Managed TOML table prefix must be a standard TOML table")
    if isinstance(prefix_node, Table):
        for srv_name in managed_names:
            _check_not_dotted_in_body(prefix_node.value.body, srv_name)
    for srv_name in sorted(managed_names):
        if srv_name in prefix_node:
            validate_managed_server_node(_toml_child(prefix_node, srv_name))
    return prefix_node


def _extract_trailing_section_comments(table: Table) -> list[Comment]:
    """Rescue comments placed after a blank line at the end of a table before the next section."""
    body = table.value.body
    idx = len(body) - 1
    comments_rev: list[Comment] = []
    while idx >= 0 and isinstance(body[idx][1], (Comment, Whitespace)):
        item = body[idx][1]
        if isinstance(item, Comment):
            comments_rev.append(item)
        idx -= 1
    if not comments_rev:
        return []
    # Only rescue comments preceded by at least one blank line (belonging to next table).
    segment = body[idx + 1 :]
    has_leading_ws = any(isinstance(it, Whitespace) for _, it in segment)
    if not has_leading_ws:
        return []
    return list(reversed(comments_rev))


def collect_rescued_comments(
    prefix_node: Table | OutOfOrderTableProxy,
    srv_name: str,
) -> list[Comment]:
    """Collect any section-header comments attached to the end of a deleted managed table."""
    if srv_name not in prefix_node:
        return []
    node = _toml_child(prefix_node, srv_name)
    if isinstance(node, Table):
        return _extract_trailing_section_comments(node)
    return []


def _build_inline_table(mapping: Mapping[str, object]) -> InlineTable:
    inline = tomlkit.inline_table()
    for key in sorted(mapping):
        val = mapping[key]
        if not isinstance(val, str):
            raise ownership_error("TOML inline header table values must be strings")
        _ = inline.append(key, val)
    return inline


def _build_env_subtable(mapping: Mapping[str, object]) -> Table:
    env_table = tomlkit.table()
    for key in sorted(mapping):
        val = mapping[key]
        if not isinstance(val, str):
            raise ownership_error("TOML env subtable values must be strings")
        _ = env_table.add(key, val)
    return env_table


def _build_tools_subtable(tools_map: Mapping[str, object]) -> Table:
    tools_super = tomlkit.table(is_super_table=True)
    for tool_name in sorted(tools_map):
        raw_cfg = tools_map[tool_name]
        if not isinstance(raw_cfg, Mapping):
            raise ownership_error("TOML tool configuration must be a mapping")
        tool_cfg = cast("Mapping[str, object]", raw_cfg)
        tool_table = tomlkit.table()
        for attr in sorted(tool_cfg):
            if attr not in MANAGED_TOOL_SCHEMA_KEYS:
                raise ownership_error("Unsupported key in managed MCP tool table")
            _ = tool_table.add(attr, tool_cfg[attr])
        _ = tools_super.add(tool_name, tool_table)
    return tools_super


def _add_server_field(tbl: Table, key: str, value: object) -> None:
    if key in ("http_headers", "env_http_headers") and isinstance(value, Mapping):
        _ = tbl.add(key, _build_inline_table(cast("Mapping[str, object]", value)))
        return
    _ = tbl.add(key, value)


def build_managed_server_table(server_data: Mapping[str, object]) -> Table:
    """Build a clean tomlkit Table for one managed server with zero interpolated comments."""
    tbl = tomlkit.table()
    deferred_env: Mapping[str, object] | None = None
    deferred_tools: Mapping[str, object] | None = None

    for key, value in server_data.items():
        if key not in MANAGED_SERVER_SCHEMA_KEYS:
            raise ownership_error("Unsupported key in managed MCP server payload")
        if key == "env" and isinstance(value, Mapping):
            deferred_env = cast("Mapping[str, object]", value)
        elif key == "tools" and isinstance(value, Mapping):
            deferred_tools = cast("Mapping[str, object]", value)
        else:
            _add_server_field(tbl, key, value)

    if deferred_env:
        _ = tbl.add("env", _build_env_subtable(deferred_env))
    if deferred_tools:
        _ = tbl.add("tools", _build_tools_subtable(deferred_tools))
    return tbl


def container_has_entries(container: Container | Table | OutOfOrderTableProxy) -> bool:
    """Return True when a TOML container/table still owns at least one key."""
    return len(container) > 0


__all__ = [
    "LEGACY_MARKER_SUBSTRINGS",
    "MANAGED_SERVER_SCHEMA_KEYS",
    "MANAGED_TOOL_SCHEMA_KEYS",
    "assert_no_smuggled_markers",
    "build_managed_server_table",
    "collect_rescued_comments",
    "container_has_entries",
    "ownership_error",
    "validate_managed_server_node",
    "validate_prefix_table_structure",
]
