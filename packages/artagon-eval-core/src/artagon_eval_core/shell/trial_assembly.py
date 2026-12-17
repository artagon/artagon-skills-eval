"""Classify one headless trial observation and assemble its frozen `FourLayerTrialTrace`."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from expression import NOTHING, Error, Ok, Option, Some
from pydantic import ValidationError

from artagon_eval_core.domain import trace_models as tm
from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.outcome import (
    OutcomeDecision,
    RawRunnerState,
    TrialRunObservation,
    classify_trial_outcome,
)
from artagon_eval_core.domain.primitives import RedactedStr, TrialId
from artagon_eval_core.ports import effects as fx
from artagon_eval_core.shell.custody_fs import tamper
from artagon_eval_core.shell.trial_fusion import FusedLayers, TrialIdentity

__all__ = ["TrialOutcome", "assemble_trial_outcome"]

_OUTPUT_TAIL_CHARS: Final[int] = 16_384


@dataclass(frozen=True, slots=True)
class TrialOutcome:
    decision: OutcomeDecision
    trace: tm.FourLayerTrialTrace


def _classify(
    result: fx.SubprocessResult, fused: FusedLayers, max_cassette_misses: int, misses: int
) -> OutcomeDecision:
    ran_clean: RawRunnerState = "completed" if result.returncode == 0 else "failed"
    observation = TrialRunObservation(
        execution_mode="headless",
        raw_runner_state="timeout" if result.timed_out else ran_clean,
        runner_exit_code=Some(result.returncode),
        shim_receipt_present=fused.shim_receipt_present,
        shim_error_exit_code=fused.shim_error_exit_code,
        quota_censored=fused.quota_censored,
        cassette_miss_exceeded=misses > max_cassette_misses,
    )
    return classify_trial_outcome(observation)


def _scrub_stdout_tail(raw: str, scrubber: fx.SecretScrubberPort) -> RedactedStr:
    """Scrub full stdout before tail-clipping so boundary-spanning secrets never leak."""
    scrubbed = scrubber.scrub(raw)
    if len(scrubbed) <= _OUTPUT_TAIL_CHARS:
        return scrubbed
    return scrubber.scrub(str(scrubbed)[-_OUTPUT_TAIL_CHARS:])


def _resolve_final_output(
    fused: FusedLayers, stdout: str, scrubber: fx.SecretScrubberPort
) -> Option[RedactedStr]:
    """Use decoded transcript text; fall back to scrubbed stdout only for non-structured output."""
    if fused.final_output_text.is_some():
        return fused.final_output_text
    if fused.structured_stdout or "transcript" in fused.layers_present:
        return NOTHING
    return Some(_scrub_stdout_tail(stdout, scrubber))


def assemble_trial_outcome(
    *,
    trial_id: TrialId,
    identity: TrialIdentity,
    auth_mode: tm.TraceAuthMode,
    max_cassette_misses: int,
    spans_seen: int,
    scrubber: fx.SecretScrubberPort,
    window: tuple[int, int, fx.SubprocessResult],
    rows: tuple[FusedLayers, tuple[tm.FileDiffRecord, ...]],
) -> EvalResult[TrialOutcome]:
    """Assemble `TrialOutcome` forwarding trial metadata, fused usage, and redacted output."""
    started, ended, result = window
    fused, diffs = rows
    misses = sum(1 for call in fused.mcp_calls if call.cassette_miss)
    observed: tuple[tm.TraceLayer, ...] = ("supervisor", *(("otel",) if spans_seen else ()))
    decision = _classify(result, fused, max_cassette_misses, misses)
    final_output = _resolve_final_output(fused, result.stdout, scrubber)
    otel_count = max(spans_seen, sum(1 for span in fused.spans if span.source_layer == "otel"))
    try:
        trial = tm.TrialRecord(
            trial_id=trial_id,
            campaign_id=identity.campaign_id,
            arm_id=identity.arm_id,
            task_id=identity.task_id,
            harness=identity.harness,
            block_id=identity.block_id,
            split=identity.split,
            model=identity.model,
            observed_model=fused.observed_model,
            effort=identity.effort,
            auth_mode=auth_mode,
            execution_mode="headless",
            status=decision.status,
            exit_code=decision.exit_code,
            redacted_count=scrubber.redacted_count,
            started_wall_ns=started,
            ended_wall_ns=ended,
            duration_ms=result.duration_ms,
            input_tokens=fused.input_tokens,
            output_tokens=fused.output_tokens,
            cache_read_tokens=fused.cache_read_tokens,
            reasoning_tokens=fused.reasoning_tokens,
            cost_usd=fused.cost_usd,
            ttft_ms=fused.ttft_ms,
            usage_complete=fused.usage_complete,
            cost_complete=fused.cost_complete,
            tool_call_count=len(fused.tool_calls),
            mcp_call_count=len(fused.mcp_calls),
            mcp_cassette_miss_count=misses,
            file_diff_count=len(diffs),
            hook_event_count=len(fused.hook_events),
            otel_span_count=otel_count,
            layers_present=tuple(dict.fromkeys((*fused.layers_present, *observed))),
        )
        trace = tm.FourLayerTrialTrace(
            trial=trial,
            spans=fused.spans,
            tool_calls=fused.tool_calls,
            mcp_calls=fused.mcp_calls,
            file_diffs=diffs,
            hook_events=fused.hook_events,
            final_output_text=final_output,
        )
    except ValidationError:
        return Error(tamper("trace_assembly_failed"))
    return Ok(TrialOutcome(decision=decision, trace=trace))
