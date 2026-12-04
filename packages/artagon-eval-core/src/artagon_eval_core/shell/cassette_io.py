"""Cassette wire models, RFC 8785 request hashing, cassette file I/O, and JSON tree helpers.

The exact hash covers the canonical request envelope. The normalized hash first drops volatile
argument keys and replaces workspace and trial-root path prefixes.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Final, Literal, TypeGuard

from expression import NOTHING, Error, Ok
from pydantic import Field, ValidationError
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import (
    EvalError,
    EvalResult,
    SchemaUsageError,
    VerifierCassetteError,
)
from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.primitives import NonEmptyStr, Sha256Hex, static_redacted_literal
from artagon_eval_core.domain.types import FrozenModel, JsonValue, PersistentMap
from artagon_eval_core.ports.effects import FilesystemPort
from artagon_eval_core.runtime.jcs import jcs_sha256

__all__ = [
    "SUPPORTED_MCP_VERSIONS",
    "Cassette",
    "CassetteInteraction",
    "CassetteResource",
    "CassetteResponse",
    "CassetteRpcError",
    "CassetteTool",
    "MatchContext",
    "RequestHashes",
    "canonical_envelope",
    "cassette_error",
    "dig",
    "dump_cassette",
    "freeze_json",
    "hash_request",
    "is_mapping",
    "is_sequence",
    "json_loads",
    "load_cassette",
    "normalize_json",
    "parse_cassette",
    "parse_json_text",
    "save_cassette",
    "thaw_json",
]

SUPPORTED_MCP_VERSIONS: Final[tuple[str, ...]] = (
    "2026-07-28",
    "2025-11-25",
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
)
WORKSPACE_PLACEHOLDER: Final[str] = "${WS}"
TRIAL_ROOT_PLACEHOLDER: Final[str] = "${TRIAL_ROOT}"
_MAX_CASSETTE_BYTES: Final[int] = 16_777_216

type JsonObject = PersistentMap[str, JsonValue]
LatencyMs = Annotated[int, Field(ge=0, le=60_000)]


def _empty_object() -> HashTrieMap[str, JsonValue]:
    return HashTrieMap()


class CassetteRpcError(FrozenModel):
    code: int
    message: str
    data: JsonValue = None


class CassetteResponse(FrozenModel):
    """One recorded reply: a result object, or a JSON-RPC error."""

    result: NullableOption[JsonObject] = NOTHING
    error: NullableOption[CassetteRpcError] = NOTHING
    latency_ms: LatencyMs = 0


class CassetteTool(FrozenModel):
    name: NonEmptyStr
    description: str
    input_schema: JsonObject = Field(alias="inputSchema")


class CassetteResource(FrozenModel):
    uri: NonEmptyStr
    name: NonEmptyStr
    mime_type: NullableOption[str] = Field(default=NOTHING, alias="mimeType")
    text: NullableOption[str] = NOTHING


class CassetteInteraction(FrozenModel):
    """One request slot: match evidence, a FIFO response queue, and an optional fallback."""

    method: NonEmptyStr
    tool_name: NullableOption[str] = NOTHING
    exact_jcs_sha256: NullableOption[Sha256Hex] = NOTHING
    normalized_jcs_sha256: NullableOption[Sha256Hex] = NOTHING
    match_keys: JsonObject = Field(default_factory=_empty_object)
    responses: tuple[CassetteResponse, ...] = ()
    default_response: NullableOption[CassetteResponse] = NOTHING


class Cassette(FrozenModel):
    schema_version: Literal["harness-eval-cassette/v1"] = "harness-eval-cassette/v1"
    server_name: NonEmptyStr
    protocol_version: str = SUPPORTED_MCP_VERSIONS[0]
    server_version: str = "1.0.0"
    tools: tuple[CassetteTool, ...]
    resources: tuple[CassetteResource, ...] = ()
    interactions: tuple[CassetteInteraction, ...]


@dataclass(frozen=True, slots=True)
class MatchContext:
    """Trial-specific values removed before the normalized hash is taken."""

    workspace_paths: tuple[str, ...] = ()
    trial_root_paths: tuple[str, ...] = ()
    volatile_args: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class RequestHashes:
    exact: Sha256Hex
    normalized: Sha256Hex


MAX_JSON_DEPTH: Final[int] = 64


def _json_usage(reason_code: str) -> EvalError:
    return SchemaUsageError(
        reason_code=reason_code,
        message=static_redacted_literal("JSON text or value is invalid"),
    )


def json_loads(text: str, decoder: Callable[[str], object] = json.loads) -> object:
    return decoder(text)


def is_mapping(value: object) -> TypeGuard[Mapping[object, object]]:
    return isinstance(value, Mapping)


def is_sequence(value: object) -> TypeGuard[list[object] | tuple[object, ...]]:
    return isinstance(value, (list, tuple))


def _json_key(key: object) -> str:
    if not isinstance(key, str):
        msg = "JSON object keys must be strings"
        raise TypeError(msg)
    return key


def _freeze(value: object, depth: int) -> JsonValue:
    if depth > MAX_JSON_DEPTH:
        msg = "JSON value is nested too deeply"
        raise ValueError(msg)
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if is_sequence(value):
        return tuple(_freeze(item, depth + 1) for item in value)
    if is_mapping(value):
        return HashTrieMap({_json_key(k): _freeze(v, depth + 1) for k, v in value.items()})
    msg = "Expected a JSON scalar, array, or object"
    raise TypeError(msg)


def freeze_json(value: object) -> EvalResult[JsonValue]:
    """Convert a decoded JSON/YAML tree into the closed immutable `JsonValue`."""
    try:
        return Ok(_freeze(value, 0))
    except (TypeError, ValueError):
        return Error(_json_usage("invalid_json_value"))


def parse_json_text(text: str) -> EvalResult[JsonValue]:
    """Decode JSON text into `JsonValue`; malformed text is a `SchemaUsageError`."""
    try:
        raw = json_loads(text)
    except (ValueError, RecursionError):
        return Error(_json_usage("invalid_json_text"))
    return freeze_json(raw)


def thaw_json(value: object) -> object:
    """Convert persistent maps and tuples back into plain `dict`/`list` for `json.dumps`."""
    if is_mapping(value):
        return {str(key): thaw_json(item) for key, item in value.items()}
    if is_sequence(value):
        return [thaw_json(item) for item in value]
    return value


def dig(node: object, path: tuple[str, ...]) -> object:
    """Walk nested mappings by key; a missing key or a non-mapping node yields `None`."""
    for key in path:
        node = node.get(key) if is_mapping(node) else None
    return node


def cassette_error(reason_code: str) -> EvalError:
    """Build the fail-closed `VerifierCassetteError` (exit 6)."""
    return VerifierCassetteError(
        reason_code=reason_code,
        message=static_redacted_literal("MCP cassette could not satisfy the request"),
    )


def canonical_envelope(method: str, params: JsonValue) -> JsonValue:
    """`tools/call` hashes `{method, name, arguments}`; any other method hashes its params."""
    empty: HashTrieMap[str, JsonValue] = HashTrieMap()
    if method == "tools/call" and isinstance(params, HashTrieMap):
        call: HashTrieMap[str, JsonValue] = HashTrieMap(
            {
                "method": method,
                "name": params.get("name"),
                "arguments": params.get("arguments", empty),
            }
        )
        return call
    envelope: HashTrieMap[str, JsonValue] = HashTrieMap(
        {"method": method, "params": empty if params is None else params}
    )
    return envelope


def _replace_paths(text: str, ctx: MatchContext) -> str:
    pairs = (
        *((path, WORKSPACE_PLACEHOLDER) for path in ctx.workspace_paths),
        *((path, TRIAL_ROOT_PLACEHOLDER) for path in ctx.trial_root_paths),
    )
    for path, token in sorted(pairs, key=lambda pair: (-len(pair[0]), pair[0])):
        if path and path != "/":
            text = text.replace(path, token)
    return text


def normalize_json(value: JsonValue, ctx: MatchContext) -> JsonValue:
    """Drop volatile keys and replace trial path prefixes, recursively."""
    if isinstance(value, HashTrieMap):
        kept: HashTrieMap[str, JsonValue] = HashTrieMap(
            {key: normalize_json(value[key], ctx) for key in value if key not in ctx.volatile_args}
        )
        return kept
    if isinstance(value, tuple):
        return tuple(normalize_json(item, ctx) for item in value)
    return _replace_paths(value, ctx) if isinstance(value, str) else value


def hash_request(method: str, params: JsonValue, ctx: MatchContext) -> EvalResult[RequestHashes]:
    """Exact and normalized RFC 8785 SHA-256 digests of one request envelope."""
    envelope = canonical_envelope(method, params)
    return jcs_sha256(envelope).bind(
        lambda exact: jcs_sha256(normalize_json(envelope, ctx)).map(
            lambda normalized: RequestHashes(exact=exact, normalized=normalized)
        )
    )


def parse_cassette(text: str) -> EvalResult[Cassette]:
    try:
        return Ok(Cassette.model_validate_json(text))
    except ValidationError:
        return Error(cassette_error("invalid_cassette"))


def dump_cassette(cassette: Cassette) -> str:
    """Deterministic wire JSON: camelCase aliases, absent optionals omitted."""
    return cassette.model_dump_json(by_alias=True, exclude_none=True, indent=2) + "\n"


def load_cassette(fs: FilesystemPort, path: Path) -> EvalResult[Cassette]:
    """Read a cassette through the `O_NOFOLLOW` port; a missing file is exit 6."""
    if not os.path.lexists(path):
        return Error(cassette_error("cassette_not_found"))
    return fs.read_regular_utf8(path, max_bytes=_MAX_CASSETTE_BYTES).bind(parse_cassette)


def save_cassette(fs: FilesystemPort, path: Path, cassette: Cassette) -> EvalResult[None]:
    """Write a recorded cassette atomically with mode 0600."""
    return fs.atomic_write_0600(path, dump_cassette(cassette).encode("utf-8"))
