"""Wire JSON serialization and error envelopes for the isolated Python DSL worker."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from enum import Enum
from typing import cast

from pydantic import BaseModel, SecretStr

from artagon_agent_gen.domain.errors import ExitCode, ReasonCode


def _model_to_wire(model: BaseModel) -> dict[str, object]:
    out: dict[str, object] = {}
    fields = type(model).model_fields
    for fname, finfo in fields.items():
        val = cast("object", getattr(model, fname))
        if val is None and fname not in model.model_fields_set:
            continue
        key = finfo.alias if finfo.alias is not None else fname
        out[key] = serialize_dsl_wire_value(val)
    return out


def serialize_dsl_wire_value(value: object) -> object:
    """Convert Pydantic models, SecretStr, PersistentMaps, and tuples to canonical wire JSON."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, SecretStr):
        return value.get_secret_value()
    if isinstance(value, Enum):
        return serialize_dsl_wire_value(cast("object", value.value))
    if isinstance(value, BaseModel):
        return _model_to_wire(value)
    if isinstance(value, Mapping):
        raw_map = cast("Mapping[object, object]", value)
        return {str(k): serialize_dsl_wire_value(v) for k, v in raw_map.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        items = cast("Iterable[object]", value)
        return [serialize_dsl_wire_value(item) for item in items]
    raise TypeError(f"Unsupported value type returned from Python DSL: {type(value).__name__}")


def _safe_wire_details(details: Mapping[str, object] | None) -> dict[str, object]:
    if details is None:
        return {}
    out: dict[str, object] = {}
    for key, val in details.items():
        try:
            out[str(key)] = serialize_dsl_wire_value(val)
        except TypeError:
            out[str(key)] = str(val)
    return out


def error_envelope(
    message: str,
    *,
    exit_code: ExitCode = ExitCode.VALIDATION,
    reason_code: ReasonCode = ReasonCode.VALIDATION_FAILED,
    details: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Build a JSON-safe error envelope returned by the isolated DSL worker."""
    return {
        "ok": False,
        "exit_code": int(exit_code),
        "reason_code": str(reason_code),
        "message": message,
        "details": _safe_wire_details(details),
    }


__all__ = ["error_envelope", "serialize_dsl_wire_value"]
