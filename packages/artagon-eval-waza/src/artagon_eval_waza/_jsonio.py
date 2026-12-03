"""Confined YAML/JSON decoding into closed immutable JsonValue trees with typed accessors."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import yaml
from expression import NOTHING, Error, Ok, Option, Some
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import RelativeRepoPath, Sha256Hex
from artagon_eval_core.domain.types import JsonValue
from artagon_eval_core.ports.effects import FilesystemPort
from artagon_eval_core.shell.cassette_io import freeze_json, parse_json_text
from artagon_eval_waza._errors import schema_error

type JsonObject = HashTrieMap[str, JsonValue]

MAX_WAZA_DOC_BYTES: Final[int] = 1_048_576


@dataclass(frozen=True, slots=True)
class LoadedDoc:
    """Decoded confined document plus the SHA-256 of its exact UTF-8 text."""

    body: JsonObject
    path: Path
    sha256: Sha256Hex


def empty_object() -> JsonObject:
    return HashTrieMap()


def _yaml_decode(text: str, decoder: Callable[[str], object] = yaml.safe_load) -> object:
    return decoder(text)


def require_object(value: JsonValue, reason_code: str) -> EvalResult[JsonObject]:
    if isinstance(value, HashTrieMap):
        return Ok(value)
    return Error(schema_error(reason_code))


def decode_yaml_object(text: str, reason_code: str) -> EvalResult[JsonObject]:
    """`yaml.safe_load` then freeze; non-JSON YAML scalars or non-mapping roots fail closed."""
    try:
        raw = _yaml_decode(text)
    except (yaml.YAMLError, RecursionError):
        return Error(schema_error(reason_code))
    return (
        freeze_json(raw)
        .map_error(lambda _err: schema_error(reason_code))
        .bind(lambda value: require_object(value, reason_code))
    )


def decode_json_object(text: str, reason_code: str) -> EvalResult[JsonObject]:
    return (
        parse_json_text(text)
        .map_error(lambda _err: schema_error(reason_code))
        .bind(lambda value: require_object(value, reason_code))
    )


def read_confined_yaml(
    fs: FilesystemPort, root: Path, rel: RelativeRepoPath, reason_code: str
) -> EvalResult[LoadedDoc]:
    """Resolve `rel` under `root` (no-follow), read bounded UTF-8, and decode a YAML mapping."""

    def decode(path: Path, text: str) -> EvalResult[LoadedDoc]:
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        return decode_yaml_object(text, reason_code).map(lambda body: LoadedDoc(body, path, digest))

    return fs.resolve_contained(root, rel).bind(
        lambda path: fs.read_regular_utf8(path, max_bytes=MAX_WAZA_DOC_BYTES).bind(
            lambda text: decode(path, text)
        )
    )


def opt_str(obj: JsonObject, key: str) -> EvalResult[Option[str]]:
    value = obj.get(key)
    if value is None:
        return Ok(NOTHING)
    if isinstance(value, str):
        return Ok(Some(value))
    return Error(schema_error("invalid_waza_field"))


def text_or(found: Option[str], default: str) -> str:
    """Stripped text when present and non-blank, otherwise `default`."""
    text: str | None = found.default_value(None)
    stripped = text.strip() if text is not None else ""
    return stripped if stripped else default


def opt_object(obj: JsonObject, key: str) -> EvalResult[JsonObject]:
    value = obj.get(key)
    if value is None:
        return Ok(empty_object())
    return require_object(value, "invalid_waza_field")


def opt_list(obj: JsonObject, key: str) -> EvalResult[tuple[JsonValue, ...]]:
    value = obj.get(key)
    if value is None:
        return Ok(())
    if isinstance(value, tuple):
        return Ok(value)
    return Error(schema_error("invalid_waza_field"))


def opt_positive_int(obj: JsonObject, key: str, default: int) -> EvalResult[int]:
    value = obj.get(key)
    if value is None:
        return Ok(default)
    if type(value) is int and value > 0:
        return Ok(value)
    return Error(schema_error("invalid_waza_field"))


def str_items(values: tuple[JsonValue, ...], reason_code: str) -> EvalResult[tuple[str, ...]]:
    if all(isinstance(item, str) for item in values):
        return Ok(tuple(item for item in values if isinstance(item, str)))
    return Error(schema_error(reason_code))
