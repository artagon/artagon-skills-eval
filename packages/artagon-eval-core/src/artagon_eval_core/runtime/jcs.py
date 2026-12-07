"""RFC 8785 canonical JSON with the harness's exact unsigned 64-bit seed extension."""

from __future__ import annotations

from hashlib import sha256

import rfc8785
from expression import Error, Ok
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult, SchemaUsageError
from artagon_eval_core.domain.primitives import Sha256Hex, static_redacted_literal
from artagon_eval_core.domain.types import JsonValue


def _invalid() -> SchemaUsageError:
    return SchemaUsageError(
        reason_code="invalid_jcs_value",
        message=static_redacted_literal("Invalid canonical JSON value"),
    )


def _sort_key(key: object) -> bytes:
    if not isinstance(key, str):
        msg = "Expected a string JSON key"
        raise TypeError(msg)
    return key.encode("utf-16-be")


def _scalar(value: object) -> bytes:
    if value is None or isinstance(value, (str, int, float)):
        return rfc8785.dumps(value)
    msg = "Expected an immutable JSON scalar, array, or object"
    raise TypeError(msg)


def _encode(value: JsonValue) -> bytes:
    if isinstance(value, HashTrieMap):
        keys = sorted(value, key=_sort_key)
        entries = (rfc8785.dumps(key) + b":" + _encode(value[key]) for key in keys)
        return b"{" + b",".join(entries) + b"}"
    if isinstance(value, tuple):
        return b"[" + b",".join(_encode(item) for item in value) + b"]"
    if isinstance(value, int) and (1 << 53) <= value < (1 << 64):
        return str(value).encode("ascii")
    return _scalar(value)


def jcs_bytes(value: JsonValue) -> EvalResult[bytes]:
    try:
        return Ok(_encode(value))
    except (ValueError, TypeError, RecursionError):
        return Error(_invalid())


def jcs_dumps(value: JsonValue) -> EvalResult[str]:
    return jcs_bytes(value).map(lambda encoded: encoded.decode("utf-8"))


def jcs_sha256(value: JsonValue) -> EvalResult[Sha256Hex]:
    return jcs_bytes(value).map(lambda encoded: sha256(encoded).hexdigest())


def format_jcs_number(num: int | float) -> EvalResult[str]:
    if type(num) not in (int, float):
        return Error(_invalid())
    return jcs_dumps(num)
