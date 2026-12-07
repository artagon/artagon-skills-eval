"""OTLP JSON attribute flattening and span normalization (normalized records or raw OTLP)."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from types import MappingProxyType

from artagon_eval_core.domain.trace_models import SpanKind, SpanStatus
from artagon_eval_core.shell.transcript.common import (
    RECORD_FAULTS,
    FaultLog,
    JsonObject,
    get_float,
    get_int,
    get_obj,
    get_seq,
    get_str,
    is_object,
    is_sequence,
)

_EXPLICIT_KINDS: Mapping[str, SpanKind] = MappingProxyType(
    {
        "invoke_agent": "invoke_agent",
        "chat": "chat",
        "execute_tool": "execute_tool",
        "mcp_rpc": "mcp_rpc",
        "hook_lifecycle": "hook_lifecycle",
        "subagent": "subagent",
        "supervisor": "supervisor",
    }
)
_OP_KINDS: Mapping[str, SpanKind] = MappingProxyType(
    {
        "chat": "chat",
        "text_completion": "chat",
        "generate_content": "chat",
        "execute_tool": "execute_tool",
        "invoke_agent": "invoke_agent",
        "create_agent": "invoke_agent",
    }
)
_STATUS_CODES: Mapping[object, SpanStatus] = MappingProxyType(
    {
        "STATUS_CODE_OK": "ok",
        "STATUS_CODE_ERROR": "error",
        "ok": "ok",
        "error": "error",
        1: "ok",
        2: "error",
    }
)


@dataclass(frozen=True, slots=True)
class RawSpan:
    """Normalized, not-yet-redacted OTel span; never persisted directly."""

    trace_id: str
    span_id: str
    parent_span_id: str | None
    name: str
    span_kind: SpanKind
    start_wall_ns: int
    end_wall_ns: int
    status: SpanStatus
    attributes: JsonObject
    ttft_ms: float | None


def _any_value(value: object) -> object:
    if not is_object(value):
        return value
    for key in ("stringValue", "boolValue", "doubleValue"):
        if key in value:
            return value.get(key)
    if "intValue" in value:
        return get_int(value, "intValue")
    array = get_obj(value, "arrayValue")
    if array:
        return tuple(_any_value(item) for item in get_seq(array, "values"))
    return None


def flatten_attributes(raw: object) -> JsonObject:
    """Accept `{k: v}` maps or OTLP `[{key, value: {stringValue|intValue|...}}]` lists."""
    if is_object(raw):
        return raw
    flat: dict[str, object] = {}
    for item in raw if is_sequence(raw) else ():
        if is_object(item):
            key = get_str(item, "key")
            if key is not None:
                flat[key] = _any_value(item.get("value"))
    return flat


def classify_span(name: str, attrs: JsonObject, explicit: str | None) -> SpanKind | None:
    """Map a span to a SpanKind; unclassifiable runtime-internal spans return None."""
    if explicit is not None and explicit in _EXPLICIT_KINDS:
        return _EXPLICIT_KINDS[explicit]
    operation = get_str(attrs, "gen_ai.operation.name")
    if operation in _OP_KINDS:
        return _OP_KINDS[operation or ""]
    if get_str(attrs, "codex.tool.phase") == "dispatch" or get_str(attrs, "gen_ai.tool.name"):
        return "execute_tool"
    if name.startswith(("mcp.", "mcp ", "tools/call")) or get_str(attrs, "mcp.method.name"):
        return "mcp_rpc"
    if name.startswith(("chat ", "chat.")):
        return "chat"
    return None


def _status(raw: object) -> SpanStatus:
    """Only a `str` or `int` code is a mapping key; a list or object code is `unset`."""
    code = raw.get("code") if is_object(raw) else raw
    if isinstance(code, bool) or not isinstance(code, (str, int)):
        return "unset"
    return _STATUS_CODES.get(code, "unset")


@dataclass(frozen=True, slots=True)
class _SpanKeys:
    """Field names for one span wire shape (raw OTLP camelCase vs normalized snake_case)."""

    kind: str | None
    span_id: str
    trace_id: str
    parent: str
    start: str
    end: str


_OTLP_KEYS = _SpanKeys(
    None, "spanId", "traceId", "parentSpanId", "startTimeUnixNano", "endTimeUnixNano"
)
_NORMALIZED_KEYS = _SpanKeys(
    "span_kind", "span_id", "trace_id", "parent_span_id", "start_wall_ns", "end_wall_ns"
)


def _from_record(record: JsonObject, *, raw_otlp: bool) -> RawSpan | None:
    keys = _OTLP_KEYS if raw_otlp else _NORMALIZED_KEYS
    name = get_str(record, "name") or "span"
    attrs = flatten_attributes(record.get("attributes"))
    kind = classify_span(name, attrs, get_str(record, keys.kind) if keys.kind else None)
    span_id = get_str(record, keys.span_id)
    if kind is None or span_id is None:
        return None
    start = get_int(record, keys.start) or 0
    end = get_int(record, keys.end) or start
    return RawSpan(
        trace_id=get_str(record, keys.trace_id) or "unknown-trace",
        span_id=span_id,
        parent_span_id=get_str(record, keys.parent),
        name=name,
        span_kind=kind,
        start_wall_ns=start,
        end_wall_ns=max(start, end),
        status=_status(record.get("status")),
        attributes=attrs,
        ttft_ms=get_float(record, "ttft_ms") or get_float(attrs, "gen_ai.response.ttft_ms"),
    )


def _otlp_spans(payload: JsonObject) -> Iterator[JsonObject]:
    for resource in get_seq(payload, "resourceSpans"):
        for scope in get_seq(resource, "scopeSpans") if is_object(resource) else ():
            for span in get_seq(scope, "spans") if is_object(scope) else ():
                if is_object(span):
                    yield span


def _span_or_none(record: JsonObject, raw_otlp: bool, log: FaultLog | None) -> RawSpan | None:
    """Normalize one span; a span that raises is dropped and tallied, never propagated."""
    try:
        return _from_record(record, raw_otlp=raw_otlp)
    except RECORD_FAULTS as exc:
        if log is not None:
            log.note("otel_span", type(exc).__name__)
        return None


def iter_raw_spans(records: tuple[object, ...], log: FaultLog | None = None) -> Iterator[RawSpan]:
    """Yield classified spans from normalized `signal=traces` records or raw OTLP payloads."""
    for record in records:
        if not is_object(record):
            continue
        normalized = get_str(record, "signal") == "traces"
        for span in (record,) if normalized else _otlp_spans(record):
            raw = _span_or_none(span, not normalized, log)
            if raw is not None:
                yield raw
