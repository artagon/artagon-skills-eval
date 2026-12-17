"""Default 4-layer trace fusion connecting `trial_executor` to `transcript.fusion`."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from functools import partial
from typing import Final, Protocol

from expression import NOTHING, Ok, Option, Some

from artagon_eval_core.domain import primitives as pr, trace_models as tm
from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.planner_models import TrialPlan
from artagon_eval_core.ports.effects import SecretScrubberPort, SubprocessResult
from artagon_eval_core.shell.transcript import DecodedTranscript, fuse_trial_trace
from artagon_eval_core.shell.transcript.common import (
    FaultLog,
    attempt,
    build_model,
    schema_failure,
)
from artagon_eval_core.shell.transcript.fusion_hooks import TrialIdentity as TranscriptIdentity
from artagon_eval_core.shell.transcript.fusion_spans import degraded_span
from artagon_eval_core.shell.trial_shim_verify import inspect_shim_status, read_verified_hooks
from artagon_eval_core.shell.trial_telemetry import (
    TelemetryByteBudget,
    read_otel_records,
    read_transcripts,
)
from artagon_eval_core.shell.workspace import TrialLayout

__all__ = [
    "FusedLayers",
    "FusionInput",
    "TraceFusion",
    "TrialIdentity",
    "fuse_headless_trial",
]

_MAX_DIAGNOSTICS: Final[int] = 16


@dataclass(frozen=True, slots=True)
class TrialIdentity:
    campaign_id: pr.CampaignId
    arm_id: pr.ArmId
    task_id: pr.TaskId
    harness: pr.HarnessName
    model: Option[pr.ModelId] = NOTHING
    effort: Option[pr.EffortLevel] = NOTHING
    block_id: Option[pr.BlockId] = NOTHING
    split: Option[pr.TaskSplit] = NOTHING


@dataclass(frozen=True, slots=True)
class FusedLayers:
    """Rows, usage metrics, and shim facts supplied by fusion; defaults to empty."""

    spans: tuple[tm.SpanRecord, ...] = ()
    tool_calls: tuple[tm.ToolCallRecord, ...] = ()
    mcp_calls: tuple[tm.McpCallRecord, ...] = ()
    hook_events: tuple[tm.HookEventRecord, ...] = ()
    layers_present: tuple[tm.TraceLayer, ...] = ()
    shim_receipt_present: bool = True
    shim_error_exit_code: Option[int] = NOTHING
    quota_censored: bool = False
    diagnostics: tuple[str, ...] = ()  # static names of dropped telemetry, never content
    observed_model: Option[pr.ModelId] = NOTHING
    input_tokens: Option[pr.NonNegInt] = NOTHING
    output_tokens: Option[pr.NonNegInt] = NOTHING
    cache_read_tokens: Option[pr.NonNegInt] = NOTHING
    reasoning_tokens: Option[pr.NonNegInt] = NOTHING
    cost_usd: Option[pr.NonNegFloat] = NOTHING
    ttft_ms: Option[pr.NonNegFloat] = NOTHING
    usage_complete: bool = False
    cost_complete: bool = False
    final_output_text: Option[pr.RedactedStr] = NOTHING
    structured_stdout: bool = False


@dataclass(frozen=True, slots=True)
class FusionInput:
    layout: TrialLayout
    plan: TrialPlan
    result: SubprocessResult
    shim_staged: bool = False
    hook_hmac_key_hex: str | None = field(default=None, repr=False)
    root_fd: int | None = None


class TraceFusion(Protocol):
    """Transcript/hook/span fusion seam."""

    def __call__(self, observed: FusionInput) -> EvalResult[FusedLayers]: ...


def _wire_status(result: SubprocessResult) -> tm.TraceWireStatus:
    if result.timed_out:
        return "timeout"
    return "completed" if result.returncode == 0 else "failed"


def _summarize(log: FaultLog) -> tuple[str, ...]:
    """Aggregate fault names into a bounded tuple such as `otel_span:TypeError x3`."""
    counts = sorted(Counter(log.entries).items())
    return tuple(f"{name} x{count}" for name, count in counts[:_MAX_DIAGNOSTICS])


def _to_layers(
    trace: tm.FourLayerTrialTrace,
    identity: TranscriptIdentity,
    scrubber: SecretScrubberPort,
    log: FaultLog,
    shim_status: tuple[bool, Option[int]],
    *,
    structured_stdout: bool,
) -> FusedLayers:
    """Project the fused trace; dropped telemetry adds one `degraded-*` supervisor span."""
    faults = _summarize(log)
    flag = (
        attempt(partial(degraded_span, identity, scrubber, faults), "fusion") if faults else NOTHING
    )
    trial = trace.trial
    shim_present, shim_exit = shim_status
    return FusedLayers(
        spans=(*trace.spans, *flag.to_list()),
        tool_calls=trace.tool_calls,
        mcp_calls=trace.mcp_calls,
        hook_events=trace.hook_events,
        layers_present=trial.layers_present,
        shim_receipt_present=shim_present,
        shim_error_exit_code=shim_exit,
        diagnostics=faults,
        observed_model=trial.observed_model,
        input_tokens=trial.input_tokens,
        output_tokens=trial.output_tokens,
        cache_read_tokens=trial.cache_read_tokens,
        reasoning_tokens=trial.reasoning_tokens,
        cost_usd=trial.cost_usd,
        ttft_ms=trial.ttft_ms,
        usage_complete=trial.usage_complete,
        cost_complete=trial.cost_complete,
        final_output_text=trace.final_output_text,
        structured_stdout=structured_stdout or ("transcript" in trial.layers_present),
    )


@dataclass(frozen=True, slots=True)
class _Telemetry:
    """Subject-controlled layers; each fallback step withholds the least trusted one."""

    transcripts: tuple[DecodedTranscript, ...]
    hook_events: tuple[object, ...]
    otel_records: tuple[object, ...]

    def fallbacks(self) -> tuple[tuple[str, _Telemetry], ...]:
        return (
            ("otel_layer_dropped", _Telemetry(self.transcripts, self.hook_events, ())),
            ("hook_layer_dropped", _Telemetry(self.transcripts, (), ())),
            ("transcript_layer_dropped", _Telemetry((), (), ())),
        )


@dataclass(frozen=True, slots=True)
class _Lenient:
    scrubber: SecretScrubberPort
    log: FaultLog


def _looks_like_structured_stdout(
    observed: FusionInput, transcripts: tuple[DecodedTranscript, ...]
) -> bool:
    if any(t.event_count > 0 for t in transcripts):
        return True
    has_skipped = any(t.skipped_lines > 0 for t in transcripts)
    for raw in observed.result.stdout.split("\n"):
        stripped = raw.strip()
        if stripped.startswith("{") and (has_skipped or not stripped.endswith("}")):
            return True
    return False


def _read_telemetry(
    observed: FusionInput, identity: TrialIdentity, lenient: _Lenient
) -> _Telemetry:
    usage_b, hook_b, rfd = TelemetryByteBudget(), TelemetryByteBudget(), observed.root_fd
    tx = read_transcripts(
        observed.layout,
        identity.harness,
        observed.result.stdout,
        lenient.scrubber,
        lenient.log,
        usage_b,
        root_fd=rfd,
    )
    otel = read_otel_records(observed.layout, identity.harness, lenient.log, usage_b, root_fd=rfd)
    hooks = read_verified_hooks(
        observed.layout.root, observed.hook_hmac_key_hex, lenient.log, hook_b, root_fd=rfd
    )
    return _Telemetry(transcripts=tx, hook_events=hooks, otel_records=otel)


def _fuse(
    identity: TranscriptIdentity,
    telemetry: _Telemetry,
    diffs: tuple[tm.FileDiffRecord, ...],
    lenient: _Lenient,
) -> Option[tm.FourLayerTrialTrace]:
    build = partial(
        fuse_trial_trace,
        identity,
        lenient.scrubber,
        hook_events=telemetry.hook_events,
        otel_records=telemetry.otel_records,
        transcripts=telemetry.transcripts,
        file_diffs=diffs,
        supervisor_observed=True,
        log=lenient.log,
    )
    return attempt(build, "fusion", lenient.log)


def _fuse_degrading(
    identity: TranscriptIdentity,
    telemetry: _Telemetry,
    diffs: tuple[tm.FileDiffRecord, ...],
    lenient: _Lenient,
    shim_status: tuple[bool, Option[int]],
    *,
    structured_stdout: bool,
) -> EvalResult[FusedLayers]:
    """Fuse all layers; when fusion still fails, withhold OTel, then hooks, then transcript."""
    fused = _fuse(identity, telemetry, diffs, lenient)
    for note, reduced in telemetry.fallbacks():
        if fused.is_some():
            break
        lenient.log.note("fusion", note)
        fused = _fuse(identity, reduced, diffs, lenient)
    if fused.is_none():
        return schema_failure("trial_fusion_failed")
    return Ok(
        _to_layers(
            fused.value,
            identity,
            lenient.scrubber,
            lenient.log,
            shim_status,
            structured_stdout=structured_stdout,
        )
    )


def fuse_headless_trial(
    observed: FusionInput,
    identity: TrialIdentity,
    auth_mode: tm.TraceAuthMode,
    window: tuple[int, int],
    diffs: tuple[tm.FileDiffRecord, ...],
    scrubber: SecretScrubberPort,
) -> EvalResult[FusedLayers]:
    """Decode subject stdout and trace-dir JSONL files, then fuse via `fuse_trial_trace`."""
    started, ended = window
    lenient = _Lenient(scrubber, FaultLog())
    shim_status = inspect_shim_status(
        observed.layout,
        str(observed.layout.trial_id),
        observed.plan,
        auth_mode,
        observed.result,
        shim_staged=observed.shim_staged,
        log=lenient.log,
        root_fd=observed.root_fd,
    )
    fields: dict[str, object] = {
        "trial_id": observed.layout.trial_id,
        "campaign_id": identity.campaign_id,
        "arm_id": identity.arm_id,
        "task_id": identity.task_id,
        "harness": identity.harness,
        "model": identity.model,
        "effort": identity.effort,
        "block_id": identity.block_id,
        "split": identity.split,
        "auth_mode": auth_mode,
        "execution_mode": "headless",
        "status": _wire_status(observed.result),
        "started_wall_ns": started,
        "ended_wall_ns": max(started, ended),
        "exit_code": Some(observed.result.returncode),
    }

    def run(tx_id: TranscriptIdentity) -> EvalResult[FusedLayers]:
        tel = _read_telemetry(observed, identity, lenient)
        structured = _looks_like_structured_stdout(observed, tel.transcripts)
        return _fuse_degrading(
            tx_id, tel, diffs, lenient, shim_status, structured_stdout=structured
        )

    return build_model(TranscriptIdentity, fields).bind(run)
