"""Shared JSON narrowing helpers and frozen pre-redacted decoded-transcript records."""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
from types import MappingProxyType
from typing import Final, Literal, TypeGuard

from expression import NOTHING, Error, Ok, Option, Some
from pydantic import ValidationError
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult, SchemaUsageError
from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.primitives import (
    HarnessName,
    ModelId,
    NonEmptyStr,
    NonNegFloat,
    NonNegInt,
    RedactedJsonValue,
    RedactedStr,
    static_redacted_literal,
)
from artagon_eval_core.domain.trace_models import ToolCallStatus
from artagon_eval_core.domain.types import FrozenModel, JsonValue

type JsonObject = Mapping[str, object]

TranscriptFormat = Literal[
    "claude_stream", "codex_exec", "codex_rollout", "agy_stream", "agy_brain", "copilot_events"
]
ReasoningKind = Literal["summary", "thinking", "commentary", "encrypted"]


class DecodedReasoning(FrozenModel):
    """One pre-redacted reasoning, thinking, or commentary entry recovered from a transcript."""

    item_id: NullableOption[RedactedStr] = NOTHING
    kind: ReasoningKind
    text: NullableOption[RedactedStr] = NOTHING
    encrypted_present: bool = False
    source_format: TranscriptFormat


class DecodedToolCall(FrozenModel):
    """One native tool call recovered from a CLI transcript, redacted before construction."""

    tool_use_id: NullableOption[NonEmptyStr] = NOTHING
    tool_name: NonEmptyStr
    status: ToolCallStatus = "unknown"
    arguments: RedactedJsonValue = None
    result_summary: NullableOption[RedactedStr] = NOTHING


class DecodedUsage(FrozenModel):
    """Token and cost usage reported by one transcript (absent fields stay Nothing)."""

    input_tokens: NullableOption[NonNegInt] = NOTHING
    output_tokens: NullableOption[NonNegInt] = NOTHING
    cache_read_tokens: NullableOption[NonNegInt] = NOTHING
    reasoning_tokens: NullableOption[NonNegInt] = NOTHING
    cost_usd: NullableOption[NonNegFloat] = NOTHING


class DecodedTranscript(FrozenModel):
    """Frozen pre-redacted projection of one native CLI transcript stream."""

    harness: HarnessName
    source_format: TranscriptFormat
    session_id: NullableOption[NonEmptyStr] = NOTHING
    observed_model: NullableOption[ModelId] = NOTHING
    tool_calls: tuple[DecodedToolCall, ...] = ()
    reasoning_items: tuple[DecodedReasoning, ...] = ()
    usage: DecodedUsage = DecodedUsage()
    final_output_text: NullableOption[RedactedStr] = NOTHING
    event_count: NonNegInt = 0
    skipped_lines: NonNegInt = 0
    redaction_applied: Literal[True] = True


def is_object(value: object) -> TypeGuard[JsonObject]:
    return isinstance(value, Mapping)


def is_sequence(value: object) -> TypeGuard[Sequence[object]]:
    return isinstance(value, (list, tuple))


def schema_failure[T](reason_code: str) -> EvalResult[T]:
    return Error(
        SchemaUsageError(
            reason_code=reason_code,
            message=static_redacted_literal("Transcript payload failed strict decoding"),
        )
    )


EMPTY_OBJECT: Final[JsonObject] = MappingProxyType({})
# Faults that one hostile telemetry record can raise; the record is dropped, fusion continues.
RECORD_FAULTS: Final = (ValueError, TypeError, RecursionError, OverflowError, KeyError, IndexError)
INT64_MAX: Final[int] = 2**63 - 1
_MAX_INT_DIGITS: Final[int] = 19  # a nanosecond wall clock needs 19 digits; `int()` caps at 4300


@dataclass(slots=True)
class FaultLog:
    """Call-local tally of dropped telemetry records: static fault names, never content."""

    entries: list[str] = field(default_factory=list[str])

    def note(self, layer: str, fault: str) -> None:
        self.entries.append(f"{layer}:{fault}")


def attempt[T](
    build: Callable[[], EvalResult[T]], layer: str, log: FaultLog | None = None
) -> Option[T]:
    """Build one record; a record that fails validation or raises is dropped and tallied."""
    try:
        result = build()
    except RECORD_FAULTS as exc:
        fault = type(exc).__name__
    else:
        if not isinstance(result, Error):
            return Some(result.ok)
        fault = result.error.reason_code
    if log is not None:
        log.note(layer, fault)
    return NOTHING


def keep_valid[A, T](
    build: Callable[[A], EvalResult[T]], items: Iterable[A], layer: str, log: FaultLog | None = None
) -> tuple[T, ...]:
    """Degrade per record: keep every record that builds, drop and tally the rest."""
    built = (attempt(partial(build, item), layer, log) for item in items)
    return tuple(value for option in built for value in option.to_list())


def load_json(text: str, decoder: Callable[[str], object] = json.loads) -> Option[object]:
    """Parse one JSON document, mapping malformed input to Nothing.

    `ValueError` covers `JSONDecodeError` and the integer digit limit of the interpreter.
    """
    try:
        doc = decoder(text)
    except (ValueError, RecursionError):
        return NOTHING
    return Some(doc)


def iter_json_objects(text: str) -> tuple[tuple[JsonObject, ...], int]:
    """Return JSON objects from JSONL text plus the count of skipped malformed lines."""
    objects: list[JsonObject] = []
    skipped = 0
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        doc = load_json(stripped).default_value(None)
        if is_object(doc):
            objects.append(doc)
        else:
            skipped += 1
    return tuple(objects), skipped


def get_obj(obj: JsonObject, key: str) -> JsonObject:
    value = obj.get(key)
    return value if is_object(value) else EMPTY_OBJECT


def get_seq(obj: JsonObject, key: str) -> tuple[object, ...]:
    value = obj.get(key)
    return tuple(value) if is_sequence(value) else ()


def get_str(obj: JsonObject, *keys: str) -> str | None:
    for key in keys:
        value = obj.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return None


def _bounded_int(value: object) -> int | None:
    """Non-negative int64 from an int or an ASCII digit string; anything else is absent."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        if not (value.isascii() and value.isdigit() and len(value) <= _MAX_INT_DIGITS):
            return None
        value = int(value)
    return value if isinstance(value, int) and 0 <= value <= INT64_MAX else None


def get_int(obj: JsonObject, *keys: str) -> int | None:
    for key in keys:
        found = _bounded_int(obj.get(key))
        if found is not None:
            return found
    return None


def finite_float(value: object) -> float | None:
    """Finite non-negative float; an int too large for a float is absent, not an error."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) and number >= 0 else None


def get_float(obj: JsonObject, *keys: str) -> float | None:
    for key in keys:
        found = finite_float(obj.get(key))
        if found is not None:
            return found
    return None


def to_json_value(value: object, depth: int = 0) -> JsonValue:
    """Convert decoded JSON into the closed immutable JsonValue (depth-bounded)."""
    if isinstance(value, float) and not math.isfinite(value):
        return None  # `1e999` parses to inf; strict JSON has no such value
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if depth >= 64:
        return "<depth-limit>"
    if is_object(value):
        return HashTrieMap({str(k): to_json_value(v, depth + 1) for k, v in value.items()})
    if is_sequence(value):
        return tuple(to_json_value(item, depth + 1) for item in value)
    return str(value)


def opt[T](value: T | None) -> Option[T]:
    return NOTHING if value is None else Some(value)


def build_model[M: FrozenModel](model_cls: type[M], fields: Mapping[str, object]) -> EvalResult[M]:
    """Construct a FrozenModel, mapping validation failure to SchemaUsageError (no raw echo)."""
    try:
        return Ok(model_cls.model_validate(dict(fields)))
    except ValidationError:
        return schema_failure(f"invalid_{model_cls.__name__}")


def sequence_results[T](results: Iterable[EvalResult[T]]) -> EvalResult[tuple[T, ...]]:
    """Collect results in order, short-circuiting on the first Error."""
    values: list[T] = []
    for result in results:
        match result:
            case Ok(value):
                values.append(value)
            case Error(err):
                return Error(err)
    return Ok(tuple(values))


def first_some[T](options: Iterable[Option[T]]) -> Option[T]:
    for candidate in options:
        if candidate.is_some():
            return candidate
    return NOTHING


def _total_int(values: Iterable[Option[int]]) -> Option[int]:
    present = [value for option in values for value in option.to_list()]
    return Some(min(sum(present), INT64_MAX)) if present else NOTHING  # saturate for BIGINT


def _total_float(values: Iterable[Option[float]]) -> Option[float]:
    present = [value for option in values for value in option.to_list()]
    return Some(math.fsum(present)) if present else NOTHING


def sum_usage(usages: Iterable[DecodedUsage]) -> DecodedUsage:
    """Field-wise sum; a field stays Nothing only when every input lacks it."""
    items = tuple(usages)
    return DecodedUsage(
        input_tokens=_total_int(u.input_tokens for u in items),
        output_tokens=_total_int(u.output_tokens for u in items),
        cache_read_tokens=_total_int(u.cache_read_tokens for u in items),
        reasoning_tokens=_total_int(u.reasoning_tokens for u in items),
        cost_usd=_total_float(u.cost_usd for u in items),
    )
