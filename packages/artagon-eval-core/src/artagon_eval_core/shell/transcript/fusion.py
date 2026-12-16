"""Fuse hook, OTel, transcript, and supervisor layers into a frozen FourLayerTrialTrace."""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial

from expression import Error, Ok

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.trace_models import (
    FileDiffRecord,
    FourLayerTrialTrace,
    HookEventRecord,
    McpCallRecord,
    SpanRecord,
    ToolCallRecord,
    TraceLayer,
    TrialRecord,
)
from artagon_eval_core.ports.effects import SecretScrubberPort
from artagon_eval_core.shell.transcript.common import (
    DecodedTranscript,
    DecodedUsage,
    FaultLog,
    build_model,
    first_some,
    keep_valid,
    sum_usage,
)
from artagon_eval_core.shell.transcript.fusion_hooks import (
    TrialIdentity,
    normalize_hook_events,
    pair_hook_tool_calls,
)
from artagon_eval_core.shell.transcript.fusion_spans import (
    derived_spans,
    otel_span,
    reasoning_spans,
    root_span,
)
from artagon_eval_core.shell.transcript.fusion_tools import reconcile_tool_calls
from artagon_eval_core.shell.transcript.otel_reducer import OtelSummary, reduce_otel


@dataclass(frozen=True, slots=True)
class _Layers:
    identity: TrialIdentity
    hooks: tuple[HookEventRecord, ...]
    otel: OtelSummary
    otel_present: bool
    transcripts: tuple[DecodedTranscript, ...]
    mcp_calls: tuple[McpCallRecord, ...]
    file_diffs: tuple[FileDiffRecord, ...]
    supervisor_observed: bool
    log: FaultLog | None = None


def _layers_present(layers: _Layers) -> tuple[TraceLayer, ...]:
    flags: tuple[tuple[TraceLayer, bool], ...] = (
        ("hook", bool(layers.hooks)),
        ("otel", layers.otel_present),
        ("transcript", any(t.event_count > 0 for t in layers.transcripts)),
        (
            "supervisor",
            layers.supervisor_observed or bool(layers.mcp_calls) or bool(layers.file_diffs),
        ),
    )
    return tuple(layer for layer, present in flags if present)


def _usage(layers: _Layers) -> tuple[DecodedUsage, bool]:
    """Resolve each token counter independently (OTel first, transcript fallback)."""
    otel, tx = layers.otel.usage, sum_usage(t.usage for t in layers.transcripts)
    inp = otel.input_tokens.or_else(tx.input_tokens)
    out = otel.output_tokens.or_else(tx.output_tokens)
    both_otel = otel.input_tokens.is_some() and otel.output_tokens.is_some()
    complete = layers.otel.usage_complete if both_otel else (inp.is_some() and out.is_some())
    usage = DecodedUsage(
        input_tokens=inp,
        output_tokens=out,
        cache_read_tokens=otel.cache_read_tokens.or_else(tx.cache_read_tokens),
        reasoning_tokens=otel.reasoning_tokens.or_else(tx.reasoning_tokens),
        cost_usd=otel.cost_usd.or_else(tx.cost_usd),
    )
    return usage, complete


def _trial(
    layers: _Layers, calls: tuple[ToolCallRecord, ...], redacted_count: int
) -> EvalResult[TrialRecord]:
    ident = layers.identity
    usage, complete = _usage(layers)
    return build_model(
        TrialRecord,
        {
            "trial_id": ident.trial_id,
            "campaign_id": ident.campaign_id,
            "arm_id": ident.arm_id,
            "task_id": ident.task_id,
            "harness": ident.harness,
            "block_id": ident.block_id,
            "split": ident.split,
            "model": ident.model,
            "observed_model": first_some(
                (
                    *(t.observed_model for t in reversed(layers.transcripts)),
                    layers.otel.observed_model,
                )
            ),
            "effort": ident.effort,
            "auth_mode": ident.auth_mode,
            "execution_mode": ident.execution_mode,
            "status": ident.status,
            "exit_code": ident.exit_code,
            "verified_success": ident.verified_success,
            "judge_score": ident.judge_score,
            "redacted_count": redacted_count,
            "started_wall_ns": ident.started_wall_ns,
            "ended_wall_ns": ident.ended_wall_ns,
            "duration_ms": (ident.ended_wall_ns - ident.started_wall_ns) / 1_000_000,
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "cache_read_tokens": usage.cache_read_tokens,
            "reasoning_tokens": usage.reasoning_tokens,
            "cost_usd": usage.cost_usd,
            "ttft_ms": layers.otel.ttft_ms,
            "usage_complete": complete,
            "cost_complete": usage.cost_usd.is_some(),
            "tool_call_count": len(calls),
            "mcp_call_count": len(layers.mcp_calls),
            "mcp_cassette_miss_count": sum(1 for c in layers.mcp_calls if c.cassette_miss),
            "file_diff_count": len(layers.file_diffs),
            "hook_event_count": len(layers.hooks),
            "otel_span_count": len(layers.otel.spans),
            "layers_present": _layers_present(layers),
        },
    )


def _spans(
    layers: _Layers, calls: tuple[ToolCallRecord, ...], scrubber: SecretScrubberPort
) -> EvalResult[tuple[SpanRecord, ...]]:
    ident = layers.identity
    known = frozenset(span.span_id for span in layers.otel.spans)
    root = root_span(ident, scrubber, otel_present=layers.otel_present)
    build = partial(otel_span, ident, known=known)
    otel = keep_valid(build, layers.otel.spans, "otel_span", layers.log)
    derived = derived_spans(ident, layers.hooks, calls, scrubber)
    reasoning = reasoning_spans(
        ident, tuple(item for t in layers.transcripts for item in t.reasoning_items), scrubber
    )
    return _join(root.map(lambda span: (span,)), Ok(otel), derived, reasoning)


def _join(*parts: EvalResult[tuple[SpanRecord, ...]]) -> EvalResult[tuple[SpanRecord, ...]]:
    spans: list[SpanRecord] = []
    for part in parts:
        match part:
            case Ok(values):
                spans.extend(values)
            case Error(err):
                return Error(err)
    return Ok(_unique(tuple(spans)))


def _unique(spans: tuple[SpanRecord, ...]) -> tuple[SpanRecord, ...]:
    """Keep the first span per span_id (root and derived ids win over colliding OTel ids)."""
    seen: dict[str, SpanRecord] = {}
    for span in spans:
        _ = seen.setdefault(span.span_id, span)
    return tuple(seen.values())


def _assemble(layers: _Layers, scrubber: SecretScrubberPort) -> EvalResult[FourLayerTrialTrace]:
    tx_calls = tuple(call for t in layers.transcripts for call in t.tool_calls)
    calls_result = reconcile_tool_calls(
        layers.identity.trial_id, pair_hook_tool_calls(layers.hooks), tx_calls, layers.otel.spans
    )
    final_text = first_some(t.final_output_text for t in reversed(layers.transcripts))

    def finish(calls: tuple[ToolCallRecord, ...]) -> EvalResult[FourLayerTrialTrace]:
        return _spans(layers, calls, scrubber).bind(
            lambda spans: _trial(layers, calls, scrubber.redacted_count).bind(
                lambda trial: build_model(
                    FourLayerTrialTrace,
                    {
                        "trial": trial,
                        "spans": spans,
                        "tool_calls": calls,
                        "mcp_calls": layers.mcp_calls,
                        "file_diffs": layers.file_diffs,
                        "hook_events": layers.hooks,
                        "final_output_text": final_text,
                    },
                )
            )
        )

    return calls_result.bind(finish)


def fuse_trial_trace(
    identity: TrialIdentity,
    scrubber: SecretScrubberPort,
    *,
    hook_events: tuple[object, ...] = (),
    otel_records: tuple[object, ...] = (),
    transcripts: tuple[DecodedTranscript, ...] = (),
    mcp_calls: tuple[McpCallRecord, ...] = (),
    file_diffs: tuple[FileDiffRecord, ...] = (),
    supervisor_observed: bool = False,
    log: FaultLog | None = None,
) -> EvalResult[FourLayerTrialTrace]:
    """Fuse all four layers; every string reaching a record is scrubbed beforehand.

    Raw hook payloads and OTel attributes pass through `scrubber` before any frozen record
    is built, and transcripts arrive already redacted. Subject-controlled hook and OTel
    records degrade per record: a malformed one is dropped and tallied in `log`. A
    supervisor row that fails validation (including a row owned by another trial) still
    returns `Error(SchemaUsageError)`.
    """
    hooks = normalize_hook_events(identity, hook_events, scrubber, log)
    otel = reduce_otel(otel_records, scrubber, log)
    return hooks.bind(
        lambda h: otel.bind(
            lambda o: _assemble(
                _Layers(
                    identity,
                    h,
                    o,
                    bool(otel_records),
                    transcripts,
                    mcp_calls,
                    file_diffs,
                    supervisor_observed,
                    log,
                ),
                scrubber,
            )
        )
    )
