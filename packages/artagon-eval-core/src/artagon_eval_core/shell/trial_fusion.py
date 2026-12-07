"""Default 4-layer trace fusion connecting `trial_executor` to `transcript.fusion`."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Final, Protocol

from expression import NOTHING, Ok, Option, Some

from artagon_eval_core.domain import trace_models as tm
from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.planner_models import TrialPlan
from artagon_eval_core.domain.primitives import ArmId, CampaignId, HarnessName, TaskId
from artagon_eval_core.ports.effects import SecretScrubberPort, SubprocessResult
from artagon_eval_core.shell.transcript import (
    DecodedTranscript,
    decode_transcript,
    fuse_trial_trace,
)
from artagon_eval_core.shell.transcript.common import (
    FaultLog,
    attempt,
    build_model,
    schema_failure,
)
from artagon_eval_core.shell.transcript.fusion_hooks import TrialIdentity as TranscriptIdentity
from artagon_eval_core.shell.transcript.fusion_spans import degraded_span
from artagon_eval_core.shell.workspace import TrialLayout

__all__ = [
    "FusedLayers",
    "FusionInput",
    "TraceFusion",
    "TrialIdentity",
    "fuse_headless_trial",
]

_MAX_TRACE_JSONL_BYTES = 16_777_216
_MAX_DIAGNOSTICS: Final[int] = 16


@dataclass(frozen=True, slots=True)
class TrialIdentity:
    campaign_id: CampaignId
    arm_id: ArmId
    task_id: TaskId
    harness: HarnessName


@dataclass(frozen=True, slots=True)
class FusedLayers:
    """Rows and shim facts supplied by the fusion callback; defaults to empty."""

    spans: tuple[tm.SpanRecord, ...] = ()
    tool_calls: tuple[tm.ToolCallRecord, ...] = ()
    mcp_calls: tuple[tm.McpCallRecord, ...] = ()
    hook_events: tuple[tm.HookEventRecord, ...] = ()
    layers_present: tuple[tm.TraceLayer, ...] = ()
    shim_receipt_present: bool = True
    shim_error_exit_code: Option[int] = NOTHING
    quota_censored: bool = False
    diagnostics: tuple[str, ...] = ()  # static names of dropped telemetry, never content


@dataclass(frozen=True, slots=True)
class FusionInput:
    layout: TrialLayout
    plan: TrialPlan
    result: SubprocessResult


class TraceFusion(Protocol):
    """Transcript/hook/span fusion seam."""

    def __call__(self, observed: FusionInput) -> EvalResult[FusedLayers]: ...


def _parse_line(line: str, decoder: Callable[[str], object] = json.loads) -> object | None:
    try:
        return decoder(line)
    except (ValueError, RecursionError):
        return None


def _read_jsonl_objects(path: Path) -> tuple[object, ...]:
    if not path.is_file() or path.is_symlink():
        return ()
    try:
        raw = path.read_bytes()
    except OSError:
        return ()
    if len(raw) > _MAX_TRACE_JSONL_BYTES:
        raw = raw[:_MAX_TRACE_JSONL_BYTES]
    items: list[object] = []
    for line in raw.decode("utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        parsed = _parse_line(stripped)
        if parsed is not None:
            items.append(parsed)
    return tuple(items)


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
) -> FusedLayers:
    """Project the fused trace; dropped telemetry adds one `degraded-*` supervisor span."""
    faults = _summarize(log)
    flag = (
        attempt(partial(degraded_span, identity, scrubber, faults), "fusion") if faults else NOTHING
    )
    return FusedLayers(
        spans=(*trace.spans, *flag.to_list()),
        tool_calls=trace.tool_calls,
        mcp_calls=trace.mcp_calls,
        hook_events=trace.hook_events,
        layers_present=trace.trial.layers_present,
        diagnostics=faults,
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


def _read_telemetry(
    observed: FusionInput, identity: TrialIdentity, lenient: _Lenient
) -> _Telemetry:
    trace_dir = observed.layout.trace
    decode = partial(decode_transcript, identity.harness, observed.result.stdout, lenient.scrubber)
    return _Telemetry(
        transcripts=tuple(attempt(decode, "transcript_layer", lenient.log).to_list()),
        hook_events=(
            *_read_jsonl_objects(trace_dir / "hook-events.jsonl"),
            *_read_jsonl_objects(trace_dir / "hook-fallback.jsonl"),
        ),
        otel_records=_read_jsonl_objects(trace_dir / "otel-spans.jsonl"),
    )


@dataclass(frozen=True, slots=True)
class _Lenient:
    scrubber: SecretScrubberPort
    log: FaultLog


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
    return Ok(_to_layers(fused.value, identity, lenient.scrubber, lenient.log))


def fuse_headless_trial(
    observed: FusionInput,
    identity: TrialIdentity,
    auth_mode: tm.TraceAuthMode,
    window: tuple[int, int],
    diffs: tuple[tm.FileDiffRecord, ...],
    scrubber: SecretScrubberPort,
) -> EvalResult[FusedLayers]:
    """Decode subject stdout and trace-dir JSONL files, then fuse via `fuse_trial_trace`.

    Telemetry is written by the evaluated agent, so it degrades instead of failing: a
    malformed record is dropped, then a whole layer if fusion still fails. Every drop is
    named in `FusedLayers.diagnostics` and flagged by one `degraded-*` supervisor span.
    Only supervisor-owned facts (identity, file diffs) can make this return `Error`.
    """
    started, ended = window
    lenient = _Lenient(scrubber, FaultLog())
    return build_model(
        TranscriptIdentity,
        {
            "trial_id": observed.layout.trial_id,
            "campaign_id": identity.campaign_id,
            "arm_id": identity.arm_id,
            "task_id": identity.task_id,
            "harness": identity.harness,
            "auth_mode": auth_mode,
            "execution_mode": "headless",
            "status": _wire_status(observed.result),
            "started_wall_ns": started,
            "ended_wall_ns": max(started, ended),
            "exit_code": Some(observed.result.returncode),
        },
    ).bind(
        lambda tx_identity: _fuse_degrading(
            tx_identity, _read_telemetry(observed, identity, lenient), diffs, lenient
        )
    )
