"""Cross-layer tool-call reconciliation (hook > transcript > OTel canonical precedence)."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from expression import NOTHING, Some

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import RedactedJsonValue, RedactedStr, TrialId
from artagon_eval_core.domain.trace_models import SpanStatus, ToolCallRecord, ToolCallStatus
from artagon_eval_core.shell.transcript.common import (
    DecodedToolCall,
    build_model,
    opt,
    sequence_results,
)
from artagon_eval_core.shell.transcript.fusion_hooks import HookToolCall
from artagon_eval_core.shell.transcript.otel_reducer import ReducedSpan

type CallLayer = Literal["hook", "transcript", "otel"]


@dataclass(frozen=True, slots=True)
class _Candidate:
    layer: CallLayer
    order: int
    tool_use_id: str | None
    tool_name: str
    start_wall_ns: int | None
    end_wall_ns: int | None
    status: ToolCallStatus
    arguments: RedactedJsonValue
    result_summary: RedactedStr | None


def _tool_status(status: SpanStatus | None) -> ToolCallStatus:
    match status:
        case "ok" | "error":
            return status
        case _:
            return "unknown"


def _from_hooks(calls: Iterable[HookToolCall]) -> list[_Candidate]:
    return [
        _Candidate(
            "hook",
            i,
            c.tool_use_id,
            c.tool_name,
            c.start_wall_ns,
            c.end_wall_ns,
            _tool_status(c.status),
            c.arguments,
            None,
        )
        for i, c in enumerate(calls)
    ]


def _from_transcripts(calls: Iterable[DecodedToolCall]) -> list[_Candidate]:
    return [
        _Candidate(
            "transcript",
            i,
            c.tool_use_id.default_value("") or None,
            c.tool_name,
            None,
            None,
            c.status,
            c.arguments,
            c.result_summary.default_value(None),
        )
        for i, c in enumerate(calls)
    ]


def _from_otel(spans: Iterable[ReducedSpan]) -> list[_Candidate]:
    tool_spans = [s for s in spans if s.span_kind == "execute_tool" and s.tool_name.is_some()]
    return [
        _Candidate(
            "otel",
            i,
            s.tool_use_id.default_value("") or None,
            s.tool_name.default_value("tool"),
            s.start_wall_ns,
            s.end_wall_ns,
            _tool_status(s.status),
            None,
            None,
        )
        for i, s in enumerate(tool_spans)
    ]


def _first[T](values: Iterable[T | None]) -> T | None:
    return next((value for value in values if value is not None), None)


def _merge(canonical: _Candidate, matches: list[_Candidate]) -> _Candidate:
    group = [canonical, *matches]
    known: list[ToolCallStatus] = [c.status for c in group if c.status != "unknown"]
    return _Candidate(
        canonical.layer,
        canonical.order,
        canonical.tool_use_id,
        canonical.tool_name,
        _first(c.start_wall_ns for c in group),
        _first(c.end_wall_ns for c in group),
        known[0] if known else "unknown",
        _first(c.arguments for c in group),
        _first(c.result_summary for c in group),
    )


def _reconcile(layers: list[list[_Candidate]]) -> list[tuple[_Candidate, bool]]:
    non_empty = [layer for layer in layers if layer]
    if not non_empty:
        return []
    canonical, others = non_empty[0], non_empty[1:]
    indexes = [{c.tool_use_id: c for c in layer if c.tool_use_id} for layer in others]
    merged: list[tuple[_Candidate, bool]] = []
    for cand in canonical:
        matches = [idx[cand.tool_use_id] for idx in indexes if cand.tool_use_id in idx]
        merged.append((_merge(cand, matches), bool(matches)))
    return merged


def _record(
    trial_id: TrialId, index: int, cand: _Candidate, fused: bool
) -> EvalResult[ToolCallRecord]:
    start, end = cand.start_wall_ns, cand.end_wall_ns
    duration = (end - start) / 1_000_000 if start is not None and end is not None else None
    return build_model(
        ToolCallRecord,
        {
            "trial_id": trial_id,
            "call_index": index,
            "tool_use_id": opt(cand.tool_use_id),
            "tool_name": cand.tool_name,
            "source_layer": "fused" if fused else cand.layer,
            "start_wall_ns": opt(start),
            "end_wall_ns": opt(end if start is None or end is None else max(start, end)),
            "duration_ms": opt(None if duration is None else max(0.0, duration)),
            "status": cand.status,
            "arguments": cand.arguments,
            "result_summary": NOTHING if cand.result_summary is None else Some(cand.result_summary),
        },
    )


def reconcile_tool_calls(
    trial_id: TrialId,
    hook_calls: tuple[HookToolCall, ...],
    transcript_calls: tuple[DecodedToolCall, ...],
    otel_spans: tuple[ReducedSpan, ...],
) -> EvalResult[tuple[ToolCallRecord, ...]]:
    """Deduplicate one invocation reported by several layers into a single ordered row.

    The highest-fidelity non-empty layer is canonical; lower layers only enrich rows that
    share a `tool_use_id`, and any row matched in two or more layers is `source_layer=fused`.
    """
    layers = [_from_hooks(hook_calls), _from_transcripts(transcript_calls), _from_otel(otel_spans)]
    merged = _reconcile(layers)
    ordered = sorted(
        merged,
        key=lambda item: (item[0].start_wall_ns is None, item[0].start_wall_ns or 0, item[0].order),
    )
    return sequence_results(
        _record(trial_id, index, cand, fused) for index, (cand, fused) in enumerate(ordered)
    )
