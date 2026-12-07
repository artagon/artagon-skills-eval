"""Explicit, bounded JSON readers for contract loaders (never called at import time)."""

from __future__ import annotations

import functools
import json
import os
import stat
from collections.abc import Callable, Mapping
from importlib.resources import files
from pathlib import Path
from typing import TYPE_CHECKING, Final, TypeGuard

from expression import Error, Ok

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_skills.contracts._common import is_json_document, is_json_object, schema_error

if TYPE_CHECKING:
    from jsonschema.protocols import Validator

__all__ = [
    "decode_json_text",
    "read_core_schema",
    "read_json_file",
    "read_packaged_json",
    "result_schema_validator",
    "validate_result_schema",
]

_MAX_JSON_BYTES: Final[int] = 4 * 1024 * 1024
_SKILLS_DATA: Final[str] = "artagon_eval_skills.data"
_CORE_SCHEMAS: Final[str] = "artagon_eval_core.data.schemas"


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            msg = "duplicate JSON key"
            raise ValueError(msg)
        result[key] = value
    return result


def _reject_constant(_token: str) -> object:
    msg = "non-finite JSON number"
    raise ValueError(msg)


def decode_json_text(text: str) -> EvalResult[object]:
    """Decode JSON, rejecting duplicate keys and NaN/Infinity constants."""
    loads: Callable[..., object] = json.loads
    try:
        return Ok(loads(text, object_pairs_hook=_unique_pairs, parse_constant=_reject_constant))
    except (ValueError, RecursionError):
        return Error(schema_error("invalid_json"))


def _is_schema(value: object) -> TypeGuard[Mapping[str, object]]:
    return is_json_object(value) and all(isinstance(key, str) for key in value)


@functools.lru_cache(maxsize=1)
def result_schema_validator() -> EvalResult[Validator]:
    """Load and compile the canonical result schema once for current-process callers."""
    from jsonschema import Draft202012Validator

    match read_core_schema("skill-eval-result"):
        case Error(err):
            return Error(err)
        case Ok(schema) if _is_schema(schema):
            validator = Draft202012Validator(schema)
            return Ok(validator)
        case _:
            return Error(schema_error("result_schema_unavailable"))


def validate_result_schema(raw: object, validator: Validator) -> bool:
    """Validate only a recursively JSON-compatible document with the cached schema."""
    return is_json_document(raw) and validator.is_valid(raw)


def _read_bounded(path: Path) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            msg = "expected a regular file"
            raise ValueError(msg)
        data = stream.read(_MAX_JSON_BYTES + 1)
    if len(data) > _MAX_JSON_BYTES:
        msg = "input exceeds the maximum size"
        raise ValueError(msg)
    return data


def read_json_file(path: Path) -> EvalResult[object]:
    """Read one regular, non-symlink, bounded UTF-8 JSON file."""
    try:
        text = _read_bounded(path).decode("utf-8")
    except (OSError, ValueError):
        return Error(schema_error("unreadable_json_file"))
    return decode_json_text(text)


def _read_resource(package: str, name: str) -> EvalResult[object]:
    try:
        text = files(package).joinpath(name).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return Error(schema_error("packaged_resource_unavailable"))
    return decode_json_text(text)


def read_packaged_json(name: str) -> EvalResult[object]:
    """Lazily read a packaged artagon_eval_skills.data JSON resource."""
    return _read_resource(_SKILLS_DATA, name)


def read_core_schema(name: str) -> EvalResult[object]:
    """Lazily read a canonical artagon_eval_core.data.schemas JSON Schema resource."""
    return _read_resource(_CORE_SCHEMAS, f"{name}.schema.json")
