"""Shared parse-boundary helpers for eval-v2 contracts (pure; zero I/O)."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Annotated, NoReturn, TypeGuard

from expression import Error, Ok
from pydantic import Field, StringConstraints, ValidationError

from artagon_eval_core.domain.errors import EvalError, EvalResult, SchemaUsageError
from artagon_eval_core.domain.model_spec import parse_optional_model_id
from artagon_eval_core.domain.primitives import static_redacted_literal
from artagon_eval_core.domain.splits import normalize_task_split
from artagon_eval_core.domain.types import FrozenModel

__all__ = [
    "CaseId",
    "JsonDocument",
    "ProvenanceToken",
    "coerce_model_token",
    "has_control_chars",
    "is_json_array",
    "is_json_document",
    "is_json_object",
    "normalize_row_splits",
    "schema_error",
    "validate_json_model",
]

PROVENANCE_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._:/+-]*$"
ProvenanceToken = Annotated[
    str, StringConstraints(min_length=1, max_length=160, pattern=PROVENANCE_PATTERN)
]
CaseId = (
    Annotated[int, Field(gt=0)]
    | Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")]
)


def schema_error(reason_code: str) -> EvalError:
    """Build a redacted SchemaUsageError (exit 2) without echoing untrusted input."""
    return SchemaUsageError(
        reason_code=reason_code,
        message=static_redacted_literal("Eval contract input failed strict schema validation"),
    )


def is_json_object(value: object) -> TypeGuard[Mapping[object, object]]:
    return isinstance(value, Mapping)


def is_json_array(value: object) -> TypeGuard[Sequence[object]]:
    return isinstance(value, list | tuple)


type JsonDocument = (
    str | int | float | bool | Mapping[str, JsonDocument] | Sequence[JsonDocument] | None
)


def is_json_document(value: object) -> TypeGuard[JsonDocument]:
    """Recursively prove a decoded value is plain JSON (string keys, JSON leaves only)."""
    if value is None or isinstance(value, str | int | float | bool):
        return True
    if is_json_object(value):
        return all(isinstance(k, str) and is_json_document(v) for k, v in value.items())
    if is_json_array(value):
        return all(is_json_document(item) for item in value)
    return False


def has_control_chars(value: object) -> bool:
    """Return True when any string key or value holds a C0 control or DEL character."""
    if isinstance(value, str):
        return any(ord(char) < 32 or ord(char) == 127 for char in value)
    if is_json_object(value):
        return any(has_control_chars(k) or has_control_chars(v) for k, v in value.items())
    if is_json_array(value):
        return any(has_control_chars(item) for item in value)
    return False


def validate_json_model[T: FrozenModel](
    model_cls: type[T], raw: object, reason_code: str = "schema_validation_failed"
) -> EvalResult[T]:
    """Validate through Pydantic JSON mode so strict wire arrays become frozen tuples."""
    try:
        payload = json.dumps(raw, allow_nan=False)
    except (TypeError, ValueError):
        return Error(schema_error("payload_not_json"))
    try:
        return Ok(model_cls.model_validate_json(payload))
    except ValidationError:
        return Error(schema_error(reason_code))


def _normalize_row(row: object) -> EvalResult[object]:
    if not is_json_object(row) or "split" not in row:
        return Ok(row)
    return normalize_task_split(row["split"]).map(lambda split: {**row, "split": split})


def normalize_row_splits(document: object, rows_key: str) -> EvalResult[object]:
    """Map split aliases in `document[rows_key]` rows; bad splits fail with SplitDataError."""
    if not is_json_object(document):
        return Ok(document)
    rows = document.get(rows_key)
    if not is_json_array(rows):
        return Ok(document)
    normalized: list[object] = []
    for row in rows:
        result = _normalize_row(row)
        if isinstance(result, Error):
            return Error(result.error)
        normalized.append(result.ok)
    return Ok({**document, rows_key: normalized})


def coerce_model_token(raw: object) -> object:
    """Map model sentinels ('', 'default', 'auto') to None before NullableOption validation."""
    if not isinstance(raw, str):
        return raw
    model: str | None = (
        parse_optional_model_id(raw)
        .map(lambda option: option.default_value(None))
        .default_with(_reject_model_token)
    )
    return model


def _reject_model_token(_error: EvalError) -> NoReturn:
    msg = "invalid model id"
    raise ValueError(msg)
