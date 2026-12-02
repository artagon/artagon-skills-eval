"""Default 4-layer trace fusion connecting `trial_executor` to `transcript.fusion`."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from expression import NOTHING, Option, Some

from artagon_eval_core.domain import trace_models as tm
from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.planner_models import TrialPlan
from artagon_eval_core.domain.primitives import ArmId, CampaignId, HarnessName, TaskId
from artagon_eval_core.ports.effects import SecretScrubberPort, SubprocessResult
from artagon_eval_core.shell.transcript import decode_transcript, fuse_trial_trace
from artagon_eval_core.shell.transcript.fusion_hooks import TrialIdentity as TranscriptIdentity
from artagon_eval_core.shell.workspace import TrialLayout

__all__ = [
    "FusedLayers",
    "FusionInput",
    "TraceFusion",
    "TrialIdentity",
    "fuse_headless_trial",
]

_MAX_TRACE_JSONL_BYTES = 16_777_216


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


def _to_layers(trace: tm.FourLayerTrialTrace) -> FusedLayers:
    return FusedLayers(
        spans=trace.spans,
        tool_calls=trace.tool_calls,
        mcp_calls=trace.mcp_calls,
        hook_events=trace.hook_events,
        layers_present=trace.trial.layers_present,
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
    tx_identity = TranscriptIdentity(
        trial_id=observed.layout.trial_id,
        campaign_id=identity.campaign_id,
        arm_id=identity.arm_id,
        task_id=identity.task_id,
        harness=identity.harness,
        auth_mode=auth_mode,
        execution_mode="headless",
        status=_wire_status(observed.result),
        started_wall_ns=started,
        ended_wall_ns=max(started, ended),
        exit_code=Some(observed.result.returncode),
    )
    trace_dir = observed.layout.trace
    otel_records = _read_jsonl_objects(trace_dir / "otel-spans.jsonl")
    hook_events = (
        *_read_jsonl_objects(trace_dir / "hook-events.jsonl"),
        *_read_jsonl_objects(trace_dir / "hook-fallback.jsonl"),
    )
    return decode_transcript(identity.harness, observed.result.stdout, scrubber).bind(
        lambda decoded: fuse_trial_trace(
            tx_identity,
            scrubber,
            hook_events=hook_events,
            otel_records=otel_records,
            transcripts=(decoded,),
            file_diffs=diffs,
            supervisor_observed=True,
        ).map(_to_layers)
    )
