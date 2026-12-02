"""Headless trial runner: layout, sink, materialize, spawn, diff, fuse, and classify."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from expression import NOTHING, Error, Ok, Option, Some
from pydantic import ValidationError
from rpds import HashTrieMap

from artagon_eval_core.domain import trace_models as tm
from artagon_eval_core.domain.auth import ApiKeyAuth, SubscriptionAuth
from artagon_eval_core.domain.errors import BillingGuardError, EvalResult, IsolationTamperError
from artagon_eval_core.domain.outcome import (
    OutcomeDecision,
    RawRunnerState,
    TrialRunObservation,
    classify_trial_outcome,
)
from artagon_eval_core.domain.planner_models import TrialPlan
from artagon_eval_core.ports import effects as fx
from artagon_eval_core.runtime.latch import CampaignAbortLatch
from artagon_eval_core.shell import workspace as ws
from artagon_eval_core.shell.custody_fs import tamper
from artagon_eval_core.shell.materializer import (
    MaterializedTrial,
    MaterializerDeps,
    TrialStaging,
    materialize_trial,
)
from artagon_eval_core.shell.otlp_sink import OtlpSink, start_otlp_sink
from artagon_eval_core.shell.trial_fusion import (
    FusedLayers,
    FusionInput,
    TraceFusion,
    TrialIdentity,
    fuse_headless_trial,
)

__all__ = [
    "FusedLayers",
    "FusionInput",
    "TraceFusion",
    "TrialDeps",
    "TrialIdentity",
    "TrialOutcome",
    "TrialSession",
    "TrialSpec",
    "execute_trial",
    "open_trial",
    "run_trial",
]

_OUTPUT_TAIL_CHARS: Final[int] = 16_384


@dataclass(frozen=True, slots=True)
class TrialDeps:
    fs: fx.FilesystemPort
    runner: fx.SubprocessPort
    clock: fx.ClockPort
    scrubber: fx.SecretScrubberPort
    keyring: fx.KeyringPort
    materializer: MaterializerDeps
    latch: CampaignAbortLatch


@dataclass(frozen=True, slots=True)
class TrialSession:
    """Open trial resources: the 0700 layout, quarantined fixture paths, and the OTLP sink."""

    layout: ws.TrialLayout
    quarantined: tuple[str, ...] = ()
    sink: OtlpSink | None = None

    @property
    def otlp_endpoint(self) -> Option[str]:
        return NOTHING if self.sink is None else Some(self.sink.endpoint)

    def close(self) -> None:
        if self.sink is not None:
            self.sink.close()


@dataclass(frozen=True, slots=True)
class TrialSpec:
    identity: TrialIdentity
    plan: TrialPlan
    auth: SubscriptionAuth | ApiKeyAuth
    timeout_seconds: float
    staging: TrialStaging | None = None
    fusion: TraceFusion | None = None
    max_cassette_misses: int = 0
    require_dbus_proxy: bool = False


@dataclass(frozen=True, slots=True)
class TrialOutcome:
    decision: OutcomeDecision
    trace: tm.FourLayerTrialTrace


def open_trial(
    deps: TrialDeps,
    base: Path,
    trial_id: str,
    *,
    fixture_src: Path | None = None,
    enable_otlp: bool = True,
) -> EvalResult[TrialSession]:
    """Check the latch, create the layout, stage the fixture, start the sink; undo on failure."""

    def start(layout: ws.TrialLayout) -> EvalResult[TrialSession]:
        staged = ws.stage_fixture(fixture_src, layout)
        if isinstance(staged, Error) or not enable_otlp:
            return staged.map(lambda moved: TrialSession(layout=layout, quarantined=moved))
        return start_otlp_sink(trace_dir=layout.trace, scrubber=deps.scrubber).map(
            lambda sink: TrialSession(layout=layout, quarantined=staged.ok, sink=sink)
        )

    made = deps.latch.check().bind(lambda _: ws.create_trial_layout(deps.fs, base, trial_id))
    opened = made.bind(start)
    if isinstance(made, Ok) and isinstance(opened, Error):
        return ws.remove_trial_layout(deps.fs, made.ok, base).bind(lambda _: opened)
    return opened


def _spawn(
    deps: TrialDeps, session: TrialSession, spec: TrialSpec, staged: MaterializedTrial
) -> EvalResult[fx.SubprocessResult]:
    """Project the keyring lease, add secrets to the child env only, and run the harness."""
    sink_env: dict[str, str] = {}
    if session.sink is not None:
        token = session.sink.bearer_token
        sink_env["OTEL_EXPORTER_OTLP_HEADERS"] = f"Authorization=Bearer%20{token}"
        deps.scrubber.register_exact_secrets((token,))
    deps.scrubber.register_exact_secrets(tuple(v for v in staged.secret_env.values() if v))
    lease_spec = fx.KeyringProjectionSpec(
        auth_mode=spec.auth.auth_mode,
        harness=spec.identity.harness,
        require_dbus_proxy=spec.require_dbus_proxy,
        api_key_ref=Some(spec.auth.api_key_ref) if isinstance(spec.auth, ApiKeyAuth) else NOTHING,
    )
    with deps.keyring.project_trial_keyring(lease_spec) as lease:
        if isinstance(lease, Error):
            return Error(lease.error)
        projected = dict(lease.ok.projected_env.items())
        env = HashTrieMap({**staged.env, **projected, **sink_env, **staged.secret_env})
        request = fx.SubprocessRequest(
            argv=spec.plan.argv,
            cwd=Path(spec.plan.cwd),
            env=env,
            timeout_seconds=spec.timeout_seconds,
        )
        return deps.latch.check().bind(lambda _: deps.runner.run(request))


def _write_logs(deps: TrialDeps, trace: Path, result: fx.SubprocessResult) -> EvalResult[None]:
    """Keep the subject output: scrubbed stdout and stderr go to 0600 files in the trace dir."""
    out = deps.scrubber.scrub(result.stdout).encode("utf-8")
    err = deps.scrubber.scrub(result.stderr).encode("utf-8")
    return deps.fs.atomic_write_0600(trace / "subject.stdout.log", out).bind(
        lambda _: deps.fs.atomic_write_0600(trace / "subject.stderr.log", err)
    )


def _assemble(
    deps: TrialDeps,
    session: TrialSession,
    spec: TrialSpec,
    window: tuple[int, int, fx.SubprocessResult],
    rows: tuple[FusedLayers, tuple[tm.FileDiffRecord, ...]],
) -> EvalResult[TrialOutcome]:
    started, ended, result = window
    fused, diffs = rows
    misses = sum(1 for call in fused.mcp_calls if call.cassette_miss)
    spans_seen = 0 if session.sink is None else session.sink.record_count
    observed: tuple[tm.TraceLayer, ...] = ("supervisor", *(("otel",) if spans_seen else ()))
    ran_clean: RawRunnerState = "completed" if result.returncode == 0 else "failed"
    observation = TrialRunObservation(
        execution_mode="headless",
        raw_runner_state="timeout" if result.timed_out else ran_clean,
        runner_exit_code=Some(result.returncode),
        shim_receipt_present=fused.shim_receipt_present,
        shim_error_exit_code=fused.shim_error_exit_code,
        quota_censored=fused.quota_censored,
        cassette_miss_exceeded=misses > spec.max_cassette_misses,
    )
    decision = classify_trial_outcome(observation)
    identity = spec.identity
    try:
        trial = tm.TrialRecord(
            trial_id=session.layout.trial_id,
            campaign_id=identity.campaign_id,
            arm_id=identity.arm_id,
            task_id=identity.task_id,
            harness=identity.harness,
            auth_mode=spec.auth.auth_mode,
            execution_mode="headless",
            status=decision.status,
            exit_code=decision.exit_code,
            redacted_count=deps.scrubber.redacted_count,
            started_wall_ns=started,
            ended_wall_ns=ended,
            duration_ms=result.duration_ms,
            tool_call_count=len(fused.tool_calls),
            mcp_call_count=len(fused.mcp_calls),
            mcp_cassette_miss_count=misses,
            file_diff_count=len(diffs),
            hook_event_count=len(fused.hook_events),
            otel_span_count=max(
                spans_seen, sum(1 for span in fused.spans if span.source_layer == "otel")
            ),
            layers_present=tuple(dict.fromkeys((*fused.layers_present, *observed))),
        )
        trace = tm.FourLayerTrialTrace(
            trial=trial,
            spans=fused.spans,
            tool_calls=fused.tool_calls,
            mcp_calls=fused.mcp_calls,
            file_diffs=diffs,
            hook_events=fused.hook_events,
            final_output_text=Some(deps.scrubber.scrub(result.stdout[-_OUTPUT_TAIL_CHARS:])),
        )
    except ValidationError:
        return Error(tamper("trace_assembly_failed"))
    return Ok(TrialOutcome(decision=decision, trace=trace))


def run_trial(deps: TrialDeps, session: TrialSession, spec: TrialSpec) -> EvalResult[TrialOutcome]:
    """Materialize, snapshot, spawn, diff, classify; a billing or isolation error trips the latch."""
    layout = session.layout
    staged = deps.latch.check().bind(
        lambda _: materialize_trial(deps.materializer, spec.plan, spec.auth, layout, spec.staging)
    )
    if isinstance(staged, Error):
        if isinstance(staged.error, (BillingGuardError, IsolationTamperError)):
            deps.latch.trip(staged.error)
        return Error(staged.error)
    before = ws.snapshot_workspace(deps.fs, layout.workspace)
    if isinstance(before, Error):
        return Error(before.error)
    started = deps.clock.wall_ns()
    ran = _spawn(deps, session, spec, staged.ok)
    if isinstance(ran, Error):
        return Error(ran.error)
    result, ended = ran.ok, max(started, deps.clock.wall_ns())
    after = _write_logs(deps, layout.trace, result).bind(
        lambda _: ws.snapshot_workspace(deps.fs, layout.workspace)
    )
    if isinstance(after, Error):
        return Error(after.error)
    diffs = ws.diff_snapshots(layout.trial_id, before.ok, after.ok)
    fusion_input = FusionInput(layout=layout, plan=spec.plan, result=result)
    fused = (
        fuse_headless_trial(
            fusion_input,
            spec.identity,
            spec.auth.auth_mode,
            (started, ended),
            diffs,
            deps.scrubber,
        )
        if spec.fusion is None
        else spec.fusion(fusion_input)
    )
    return fused.bind(
        lambda layers: _assemble(deps, session, spec, (started, ended, result), (layers, diffs))
    )


def execute_trial(
    deps: TrialDeps,
    session: TrialSession,
    build_spec: Callable[[TrialSession], EvalResult[TrialSpec]],
) -> EvalResult[TrialOutcome]:
    """Plan an open session through `build_spec`, run it, and always close the sink."""
    try:
        return build_spec(session).bind(lambda spec: run_trial(deps, session, spec))
    finally:
        session.close()
