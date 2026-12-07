"""OTLP metric reduction: delta/cumulative token + cost sums and histogram TTFT."""

from __future__ import annotations

import itertools
import math
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Literal

from artagon_eval_core.shell.transcript.common import (
    EMPTY_OBJECT,
    RECORD_FAULTS,
    FaultLog,
    JsonObject,
    get_float,
    get_int,
    get_obj,
    get_seq,
    get_str,
    is_object,
)
from artagon_eval_core.shell.transcript.otel_attrs import flatten_attributes

type Counter = Literal["input", "output", "cache_read", "reasoning", "cost"]
type StreamKey = tuple[str, ...]

_TOKEN_TYPES: Mapping[str, Counter] = MappingProxyType(
    {
        "input": "input",
        "output": "output",
        "cacheread": "cache_read",
        "cache_read": "cache_read",
        "cached_input": "cache_read",
        "reasoning": "reasoning",
        "thinking": "reasoning",
    }
)
_CUMULATIVE = 2


@dataclass(frozen=True, slots=True)
class MetricUsage:
    """Reduced metric totals; `None` means the counter was never reported."""

    totals: Mapping[Counter, float]
    usage_complete: bool
    ttft_ms: float | None


@dataclass(frozen=True, slots=True)
class _Point:
    counter: Counter
    cumulative: bool
    stream: StreamKey
    epoch: tuple[str, str]
    time_ns: int
    value: float


@dataclass(slots=True)
class _Acc:
    points: list[_Point] = field(default_factory=list[_Point])
    ttft: list[float] = field(default_factory=list[float])


def _counter(metric_name: str, attrs: JsonObject) -> Counter | None:
    if metric_name.endswith("cost.usage"):
        return "cost"
    if not metric_name.endswith("token.usage"):
        return None
    raw = (get_str(attrs, "gen_ai.token.type", "type") or "").lower()
    return _TOKEN_TYPES.get(raw)


def _value(point: JsonObject) -> float | None:
    as_int = get_int(point, "asInt")
    return float(as_int) if as_int is not None else get_float(point, "asDouble")


def _resource_key(resource: object) -> str:
    attrs = flatten_attributes(resource.get("attributes")) if is_object(resource) else EMPTY_OBJECT
    return repr(sorted((str(k), repr(v)) for k, v in attrs.items()))


def _point(raw: object, name: str, cumulative: bool, prefix: StreamKey) -> _Point | None:
    """One counter data point keyed by (resource, scope, metric, start, attributes)."""
    if not is_object(raw):
        return None
    attrs = flatten_attributes(raw.get("attributes"))
    counter, value = _counter(name, attrs), _value(raw)
    if counter is None or value is None:
        return None
    start = get_str(raw, "startTimeUnixNano") or ""
    end = get_str(raw, "timeUnixNano") or ""
    stream = (*prefix, name, start, repr(sorted((k, repr(v)) for k, v in attrs.items())))
    time_ns = get_int(raw, "timeUnixNano") or 0
    return _Point(counter, cumulative, stream, (start, end), time_ns, value)


def _sum_points(acc: _Acc, metric: JsonObject, prefix: StreamKey) -> None:
    name = get_str(metric, "name") or ""
    body = get_obj(metric, "sum") or get_obj(metric, "gauge")
    cumulative = get_int(body, "aggregationTemporality") == _CUMULATIVE
    points = (_point(raw, name, cumulative, prefix) for raw in get_seq(body, "dataPoints"))
    acc.points.extend(point for point in points if point is not None)


def _ttft_points(acc: _Acc, metric: JsonObject) -> None:
    scale = 1000.0 if get_str(metric, "unit") in ("s", None) else 1.0
    for raw in get_seq(get_obj(metric, "histogram"), "dataPoints"):
        if not is_object(raw):
            continue
        low = get_float(raw, "min")
        count = get_int(raw, "count") or 0
        total = get_float(raw, "sum")
        if low is None and total is not None and count > 0:
            low = total / count
        if low is not None:
            acc.ttft.append(low * scale)


def _iter_scopes(record: JsonObject) -> Iterator[tuple[StreamKey, JsonObject]]:
    resources = get_seq(record, "resourceMetrics") or (record.get("resource_metrics"),)
    for resource in resources:
        if not is_object(resource):
            continue
        res_key = _resource_key(resource.get("resource"))
        for scope in get_seq(resource, "scopeMetrics"):
            if is_object(scope):
                yield (res_key, get_str(get_obj(scope, "scope"), "name") or ""), scope


def _cumulative_total(values: list[tuple[int, float]]) -> float:
    """Reset-aware cumulative total: bank the prior peak whenever the series drops."""
    ordered = [value for _, value in sorted(values, key=lambda item: item[0])]
    banked = sum(prev for prev, nxt in itertools.pairwise(ordered) if nxt < prev)
    return banked + (ordered[-1] if ordered else 0.0)


def _totals(points: list[_Point]) -> dict[Counter, float]:
    totals: dict[Counter, float] = {}
    streams: dict[StreamKey, list[tuple[int, float]]] = {}
    stream_counter: dict[StreamKey, Counter] = {}
    for point in points:
        if point.cumulative:
            streams.setdefault(point.stream, []).append((point.time_ns, point.value))
            stream_counter[point.stream] = point.counter
        else:
            totals[point.counter] = totals.get(point.counter, 0.0) + point.value
    for key, values in streams.items():
        counter = stream_counter[key]
        totals[counter] = totals.get(counter, 0.0) + _cumulative_total(values)
    return totals


def _complete(points: list[_Point]) -> bool:
    epochs: dict[tuple[str, str], set[Counter]] = {}
    for point in points:
        if point.counter in ("input", "output"):
            epochs.setdefault(point.epoch, set()).add(point.counter)
    return bool(epochs) and all({"input", "output"} <= seen for seen in epochs.values())


def _record_points(record: JsonObject) -> _Acc:
    part = _Acc()
    for prefix, scope in _iter_scopes(record):
        for metric in get_seq(scope, "metrics"):
            if not is_object(metric):
                continue
            if "time_to_first_token" in (get_str(metric, "name") or ""):
                _ttft_points(part, metric)
            else:
                _sum_points(part, metric, prefix)
    return part


def reduce_metrics(records: tuple[object, ...], log: FaultLog | None = None) -> MetricUsage:
    """Reduce `signal=metrics` records or raw `resourceMetrics` payloads to usage totals.

    A record that raises contributes nothing: it is dropped whole and tallied in `log`.
    """
    acc = _Acc()
    for record in records:
        if not is_object(record) or get_str(record, "signal") == "traces":
            continue
        try:
            part = _record_points(record)
        except RECORD_FAULTS as exc:
            if log is not None:
                log.note("otel_metric", type(exc).__name__)
            continue
        acc.points.extend(part.points)
        acc.ttft.extend(part.ttft)
    ttft = [value for value in acc.ttft if math.isfinite(value)]
    return MetricUsage(
        totals=MappingProxyType(_totals(acc.points)),
        usage_complete=_complete(acc.points),
        ttft_ms=min(ttft) if ttft else None,
    )
