"""Confined strict loaders for v2 MCP bundles, policies, server maps, and tool-groups."""

from __future__ import annotations

import importlib.resources
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Protocol, cast

import yaml
from pydantic import BaseModel, ValidationError

from artagon_agent_gen.domain.base import FrozenBase
from artagon_agent_gen.domain.collections import PersistentMap
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.mcp.bundle import McpBundleSpec
from artagon_agent_gen.domain.mcp.catalog import McpToolGroupsCatalog
from artagon_agent_gen.domain.mcp.policy import ActiveMcpServerKey, McpPolicySpec
from artagon_agent_gen.domain.mcp.servers import McpServerSpec
from artagon_agent_gen.domain.primitives import RawEnvVarName, RawSafeRelPath, SafeRelPath
from artagon_agent_gen.domain.validation_errors import validation_error_details
from artagon_agent_gen.ports.env import EnvPort
from artagon_agent_gen.ports.filesystem import ConfinedRoot, FilesystemPort
from artagon_agent_gen.shell.env import OsEnvAdapter
from artagon_agent_gen.shell.fs import DirFdFilesystemAdapter
from artagon_agent_gen.shell.loaders._yaml_strict import preflight_yaml
from artagon_agent_gen.shims.parsing import DuplicateJsonKeyError, loads_json_unique_keys
from artagon_agent_gen.shims.paths import validate_safe_rel_path


class _YamlMarkedNode(Protocol):
    @property
    def start_mark(self) -> yaml.error.Mark | None: ...


class _YamlMappingNodeView(_YamlMarkedNode, Protocol):
    @property
    def value(self) -> Sequence[tuple[_YamlMarkedNode, _YamlMarkedNode]]: ...


class _YamlNodeConstructor(Protocol):
    def construct_object(self, node: _YamlMarkedNode, deep: bool = False) -> object: ...


class _YamlSingleDocLoader(Protocol):
    def get_single_data(self) -> object: ...


class _UniqueKeySafeLoader(yaml.SafeLoader):
    """YAML SafeLoader subclass forbidding duplicate and non-string mapping keys."""


def _construct_unique_mapping(
    loader: yaml.SafeLoader,
    node: yaml.nodes.MappingNode,
    deep: bool = False,
) -> dict[str, object]:
    return _construct_unique_pairs(cast("_YamlNodeConstructor", loader), node, deep=deep)


def _construct_unique_pairs(
    ctor: _YamlNodeConstructor,
    node: _YamlMappingNodeView,
    *,
    deep: bool,
) -> dict[str, object]:
    mapping: dict[str, object] = {}
    for key_node, value_node in node.value:
        key = ctor.construct_object(key_node, deep=deep)
        if not isinstance(key, str):
            raise yaml.constructor.ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                "YAML mapping keys must be strings",
                key_node.start_mark,
            )
        if key in mapping:
            raise yaml.constructor.ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                "Duplicate YAML mapping key",
                key_node.start_mark,
            )
        mapping[key] = ctor.construct_object(value_node, deep=deep)
    return mapping


_UniqueKeySafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_unique_mapping,
)


class _ServersMapEnvelope(FrozenBase):
    """Internal validated envelope ensuring schema-walking error redaction on server maps."""

    servers: PersistentMap[ActiveMcpServerKey, McpServerSpec]


def _parse_error(message: str) -> DomainError:
    return DomainError(
        message,
        exit_code=ExitCode.VALIDATION,
        reason_code=ReasonCode.SCHEMA_PARSE_ERROR,
    )


def strict_json_loads(raw: str) -> object:
    """Parse strict RFC 8259 LF-only JSON rejecting duplicate keys and non-finite numbers."""
    if "\r" in raw:
        raise _parse_error("CR/CRLF line endings are forbidden in JSON input")
    try:
        return loads_json_unique_keys(raw)
    except (DuplicateJsonKeyError, ValueError, json.JSONDecodeError) as exc:
        raise _parse_error("Invalid JSON syntax or duplicate key detected") from exc


def _load_single_document(loader: _YamlSingleDocLoader) -> object:
    return loader.get_single_data()


def strict_yaml_loads(raw: str) -> object:
    """Parse LF-only YAML rejecting duplicate keys, non-string keys, and unsafe tags."""
    if "\r" in raw:
        raise _parse_error("CR/CRLF line endings are forbidden in YAML input")
    loader = _UniqueKeySafeLoader(raw)
    try:
        loaded = _load_single_document(loader)
    except yaml.YAMLError as exc:
        raise _parse_error("Invalid YAML syntax or duplicate key detected") from exc
    finally:
        loader.dispose()
    return loaded


def _decode_utf8_bytes(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _parse_error("Input file is not valid UTF-8") from exc


def _read_confined_file_text(path: Path, *, fs: FilesystemPort | None = None) -> str:
    adapter: FilesystemPort = DirFdFilesystemAdapter() if fs is None else fs
    try:
        rel_name = RawSafeRelPath(validate_safe_rel_path(path.name))
    except ValueError as exc:
        raise DomainError(
            "Invalid file name for confined MCP input",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
        ) from exc
    root = adapter.open_root(path.parent, writable=False)
    try:
        snap = adapter.read_regular_snapshot(root, rel_name)
    finally:
        adapter.close_root(root)
    if not snap.exists or snap.content is None:
        raise DomainError(
            "Requested MCP input file does not exist",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.IO_CONFIG_ERROR,
        )
    return _decode_utf8_bytes(snap.content)


def _parse_structured_text(text: str, suffix: str) -> object:
    lower = suffix.lower()
    if lower == ".json":
        return strict_json_loads(text)
    if lower in (".yaml", ".yml"):
        preflight_yaml(text, source="<mcp-yaml>")
        return strict_yaml_loads(text)
    raise _parse_error("Unsupported MCP file extension; expected .json, .yaml, or .yml")


def _validate_model[ModelT: BaseModel](
    model_cls: type[ModelT],
    payload: object,
    *,
    error_message: str,
) -> ModelT:
    if not isinstance(payload, Mapping):
        raise DomainError(
            error_message,
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    raw_map = cast("Mapping[object, object]", payload)
    try:
        return model_cls.model_validate(dict(raw_map))
    except ValidationError as exc:
        raise DomainError(
            error_message,
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
            details=validation_error_details(exc, model_cls),
        ) from exc


def load_tool_groups_catalog(
    explicit_path: Path | None = None,
    *,
    fs: FilesystemPort | None = None,
    env: EnvPort | None = None,
) -> McpToolGroupsCatalog:
    """Load canonical mcp-tool-groups.json (explicit -> MCP_TOOL_GROUPS_PATH -> bundled)."""
    if explicit_path is not None:
        raw_text = _read_confined_file_text(explicit_path, fs=fs)
        return _validate_model(
            McpToolGroupsCatalog,
            strict_json_loads(raw_text),
            error_message="Invalid MCP tool-groups catalog specification",
        )
    env_adapter: EnvPort = OsEnvAdapter() if env is None else env
    env_path = (env_adapter.get(RawEnvVarName("MCP_TOOL_GROUPS_PATH")) or "").strip()
    if env_path:
        raw_text = _read_confined_file_text(Path(env_path), fs=fs)
        return _validate_model(
            McpToolGroupsCatalog,
            strict_json_loads(raw_text),
            error_message="Invalid MCP tool-groups catalog specification",
        )
    bundled = importlib.resources.files("artagon_agent_gen.shell.mcp.data").joinpath(
        "mcp-tool-groups.json"
    )
    return _validate_model(
        McpToolGroupsCatalog,
        strict_json_loads(bundled.read_text(encoding="utf-8")),
        error_message="Invalid bundled MCP tool-groups catalog",
    )


def load_mcp_policy(path: Path, *, fs: FilesystemPort | None = None) -> McpPolicySpec:
    """Load and validate an MCP policy JSON/YAML document with redacted validation errors."""
    parsed = _parse_structured_text(_read_confined_file_text(path, fs=fs), path.suffix)
    return _validate_model(McpPolicySpec, parsed, error_message="Invalid MCP policy specification")


def load_mcp_policy_from_root(
    root: ConfinedRoot,
    rel_path: SafeRelPath,
    fs: FilesystemPort,
) -> McpPolicySpec | None:
    """Load an MCP policy file relative to an open ConfinedRoot, returning None if absent."""
    snap = fs.read_regular_snapshot(root, rel_path)
    if not snap.exists or snap.content is None:
        return None
    parsed = _parse_structured_text(_decode_utf8_bytes(snap.content), Path(str(rel_path)).suffix)
    return _validate_model(McpPolicySpec, parsed, error_message="Invalid MCP policy specification")


def load_mcp_bundle(path: Path, *, fs: FilesystemPort | None = None) -> McpBundleSpec:
    """Load and validate a v2 McpBundleSpec from YAML or JSON with zero-leak error projection."""
    parsed = _parse_structured_text(_read_confined_file_text(path, fs=fs), path.suffix)
    return _validate_model(McpBundleSpec, parsed, error_message="Invalid MCP bundle specification")


def load_mcp_servers_map(
    path: Path,
    *,
    fs: FilesystemPort | None = None,
) -> PersistentMap[ActiveMcpServerKey, McpServerSpec]:
    """Load strict v2 MCP server specs from a bundle or `servers`/`mcpServers` document."""
    parsed = _parse_structured_text(_read_confined_file_text(path, fs=fs), path.suffix)
    if not isinstance(parsed, Mapping):
        raise DomainError(
            "MCP servers document root must be an object",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    root_map = cast("Mapping[str, object]", parsed)
    if "schema_version" in root_map or "scope" in root_map:
        return _validate_model(
            McpBundleSpec, root_map, error_message="Invalid MCP bundle specification"
        ).servers
    raw_servers = root_map.get("servers") if "servers" in root_map else root_map.get("mcpServers")
    if not isinstance(raw_servers, Mapping):
        raise DomainError(
            "Expected 'servers' or 'mcpServers' object in MCP servers document",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    wrapped: dict[str, object] = {"servers": cast("Mapping[object, object]", raw_servers)}
    return _validate_model(
        _ServersMapEnvelope, wrapped, error_message="Invalid MCP server declarations"
    ).servers


__all__ = [
    "load_mcp_bundle",
    "load_mcp_policy",
    "load_mcp_policy_from_root",
    "load_mcp_servers_map",
    "load_tool_groups_catalog",
    "strict_json_loads",
    "strict_yaml_loads",
]
