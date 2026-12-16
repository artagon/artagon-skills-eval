"""Reduce OTLP span/metric records into frozen redacted spans and a usage/cost summary."""

from __future__ import annotations

from collections.abc import Mapping
from functools import partial

from expression import NOTHING, Option, Some
from pydantic import Field
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.primitives import (
    MODEL_SENTINELS,
    ModelId,
    NonEmptyStr,
    NonNegFloat,
    NonNegInt,
    RedactedJsonValue,
    RedactedStr,
)
from artagon_eval_core.domain.trace_models import SpanKind, SpanStatus
from artagon_eval_core.domain.types import FrozenModel, PersistentMap, empty_persistent_map
from artagon_eval_core.ports.effects import SecretScrubberPort
from artagon_eval_core.shell.transcript.common import (
    INT64_MAX,
    DecodedUsage,
    FaultLog,
    JsonObject,
    build_model,
    finite_float,
    first_some,
    get_float,
    get_int,
    get_str,
    keep_valid,
    opt,
    sum_usage,
    to_json_value,
)
from artagon_eval_core.shell.transcript.otel_attrs import RawSpan, iter_raw_spans
from artagon_eval_core.shell.transcript.otel_metrics import Counter, MetricUsage, reduce_metrics


class ReducedSpan(FrozenModel):
    """One classified OTel span with redacted name and attributes."""

    trace_id: NonEmptyStr
    span_id: NonEmptyStr
    parent_span_id: NullableOption[NonEmptyStr] = NOTHING
    name: RedactedStr
    span_kind: SpanKind
    start_wall_ns: NonNegInt
    end_wall_ns: NonNegInt
    status: SpanStatus
    model: NullableOption[ModelId] = NOTHING
    tool_name: NullableOption[NonEmptyStr] = NOTHING
    tool_use_id: NullableOption[NonEmptyStr] = NOTHING
    usage: DecodedUsage = DecodedUsage()
    ttft_ms: NullableOption[NonNegFloat] = NOTHING
    attributes: PersistentMap[str, RedactedJsonValue] = Field(default_factory=empty_persistent_map)


class OtelSummary(FrozenModel):
    """Reduced OTel layer: spans, rolled-up usage, completeness flags, and TTFT."""

    spans: tuple[ReducedSpan, ...] = ()
    usage: DecodedUsage = DecodedUsage()
    usage_complete: bool = False
    cost_complete: bool = False
    ttft_ms: NullableOption[NonNegFloat] = NOTHING
    observed_model: NullableOption[ModelId] = NOTHING
    record_count: NonNegInt = 0


def span_usage(attrs: JsonObject) -> DecodedUsage:
    return DecodedUsage(
        input_tokens=opt(get_int(attrs, "gen_ai.usage.input_tokens")),
        output_tokens=opt(get_int(attrs, "gen_ai.usage.output_tokens")),
        cache_read_tokens=opt(get_int(attrs, "gen_ai.usage.cache_read_input_tokens")),
        reasoning_tokens=opt(get_int(attrs, "gen_ai.usage.reasoning_tokens")),
        cost_usd=opt(get_float(attrs, "gen_ai.usage.cost_usd")),
    )


def _model(attrs: JsonObject) -> str | None:
    model = get_str(attrs, "gen_ai.response.model", "gen_ai.request.model")
    return None if model is None or model.strip().lower() in MODEL_SENTINELS else model


def _walk_covered(by_id: Mapping[str, RawSpan], memo: dict[str, bool], start: str | None) -> bool:
    """True when `start` or any ancestor already carries usage (iterative, cycle-safe)."""
    path: list[str] = []
    seen: set[str] = set()
    cursor, covered = start, False
    while cursor is not None and cursor in by_id and cursor not in seen:
        if cursor in memo:
            covered = memo[cursor]
            break
        path.append(cursor)
        seen.add(cursor)
        if span_usage(by_id[cursor].attributes) != DecodedUsage():
            covered = True
            break
        cursor = by_id[cursor].parent_span_id
    memo.update(dict.fromkeys(path, covered))
    return covered


def rollup_usage(spans: tuple[RawSpan, ...]) -> DecodedUsage:
    """Sum usage of top-most usage-carrying spans so nested rollups never double count."""
    by_id = {span.span_id: span for span in spans}
    memo: dict[str, bool] = {}
    counted = (
        span_usage(span.attributes)
        for span in spans
        if span_usage(span.attributes) != DecodedUsage()
        and not _walk_covered(by_id, memo, span.parent_span_id)
    )
    return sum_usage(counted)


def _dedupe(spans: tuple[RawSpan, ...]) -> tuple[RawSpan, ...]:
    seen: dict[str, RawSpan] = {}
    for span in spans:
        _ = seen.setdefault(span.span_id, span)
    return tuple(seen.values())


def _reduce_span(span: RawSpan, scrubber: SecretScrubberPort) -> EvalResult[ReducedSpan]:
    attrs = span.attributes
    scrubbed = scrubber.scrub_json(to_json_value(attrs))
    empty: HashTrieMap[str, RedactedJsonValue] = HashTrieMap()
    return build_model(
        ReducedSpan,
        {
            "trace_id": span.trace_id,
            "span_id": span.span_id,
            "parent_span_id": opt(span.parent_span_id),
            "name": scrubber.scrub(span.name),
            "span_kind": span.span_kind,
            "start_wall_ns": span.start_wall_ns,
            "end_wall_ns": span.end_wall_ns,
            "status": span.status,
            "model": opt(_model(attrs)),
            "tool_name": opt(get_str(attrs, "gen_ai.tool.name", "tool_name")),
            "tool_use_id": opt(get_str(attrs, "gen_ai.tool.call.id", "call_id", "tool_use_id")),
            "usage": span_usage(attrs),
            "ttft_ms": opt(span.ttft_ms),
            "attributes": scrubbed if isinstance(scrubbed, HashTrieMap) else empty,
        },
    )


def _summary_fields(raw: tuple[RawSpan, ...], metrics: MetricUsage) -> tuple[DecodedUsage, bool]:
    from_spans = rollup_usage(raw)
    totals = metrics.totals

    def token(name: Counter) -> Option[int]:
        value = finite_float(totals.get(name))  # a float sum can overflow to inf
        return NOTHING if value is None else Some(min(int(value), INT64_MAX))

    from_metrics = DecodedUsage(
        input_tokens=token("input"),
        output_tokens=token("output"),
        cache_read_tokens=token("cache_read"),
        reasoning_tokens=token("reasoning"),
        cost_usd=opt(finite_float(totals.get("cost"))),
    )
    if from_spans != DecodedUsage():
        merged = DecodedUsage(
            input_tokens=from_spans.input_tokens.or_else(from_metrics.input_tokens),
            output_tokens=from_spans.output_tokens.or_else(from_metrics.output_tokens),
            cache_read_tokens=from_spans.cache_read_tokens.or_else(from_metrics.cache_read_tokens),
            reasoning_tokens=from_spans.reasoning_tokens.or_else(from_metrics.reasoning_tokens),
            cost_usd=from_spans.cost_usd.or_else(from_metrics.cost_usd),
        )
        metrics_main = (
            from_spans.input_tokens.is_none() and from_metrics.input_tokens.is_some()
        ) or (from_spans.output_tokens.is_none() and from_metrics.output_tokens.is_some())
        present = merged.input_tokens.is_some() and merged.output_tokens.is_some()
        return merged, (present and (metrics.usage_complete if metrics_main else True))
    return from_metrics, metrics.usage_complete


def reduce_otel(
    records: tuple[object, ...], scrubber: SecretScrubberPort, log: FaultLog | None = None
) -> EvalResult[OtelSummary]:
    """Reduce normalized or raw OTLP records; unclassified internal spans are dropped.

    Degrades per record: a span or metric record that raises or fails validation is dropped
    and tallied in `log`; the remaining records still reduce to a summary.
    """
    raw = _dedupe(tuple(iter_raw_spans(records, log)))
    metrics = reduce_metrics(records, log)
    spans = keep_valid(partial(_reduce_span, scrubber=scrubber), raw, "otel_span", log)
    kept_ids = frozenset(span.span_id for span in spans)
    kept = tuple(span for span in raw if span.span_id in kept_ids)
    usage, complete = _summary_fields(kept, metrics)
    span_ttfts = [span.ttft_ms for span in kept if span.ttft_ms is not None]
    ttft = metrics.ttft_ms if metrics.ttft_ms is not None else min(span_ttfts, default=None)
    return build_model(
        OtelSummary,
        {
            "spans": spans,
            "usage": usage,
            "usage_complete": complete,
            "cost_complete": usage.cost_usd.is_some(),
            "ttft_ms": opt(ttft),
            "observed_model": first_some(span.model for span in spans),
            "record_count": len(records),
        },
    )
