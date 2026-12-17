"""Production `CampaignService` wiring domain scheduler, shell executor, and DuckDB store."""

from __future__ import annotations

import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from expression import Error, Ok, Some
from rpds import HashTrieMap

from artagon_eval_core.cli.cmd_trace import AnalysisSamples, persist_model, verify_manifest
from artagon_eval_core.cli.overlays import load_model
from artagon_eval_core.cli.services import CampaignStatus, RunRequest, invalid
from artagon_eval_core.cli.wiring_io import load_campaign_traces
from artagon_eval_core.domain.capability import HarnessCapability
from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.planner import build_trial_plan
from artagon_eval_core.domain.planner_models import (
    PASSTHROUGH_ENV_KEYS,
    PinnedBinaryIdentity,
    TrialPlanRequest,
)
from artagon_eval_core.domain.primitives import ArmId, BlockId, CampaignId, TaskId, TrialId
from artagon_eval_core.domain.protocol import FrozenManifest, ResolvedArm
from artagon_eval_core.domain.schedule import CampaignSchedule, ScheduleSlot, build_abba_schedule
from artagon_eval_core.domain.splits import ProtocolTaskSpec
from artagon_eval_core.domain.stats_inference import TrialScoreSample
from artagon_eval_core.domain.trace_models import FourLayerTrialTrace
from artagon_eval_core.ports import effects as fx
from artagon_eval_core.runtime.latch import CampaignAbortLatch
from artagon_eval_core.shell.catalog_loader import load_capability
from artagon_eval_core.shell.custody_fs import tamper
from artagon_eval_core.shell.keyring import PosixKeyringPort
from artagon_eval_core.shell.materializer import MaterializerDeps
from artagon_eval_core.shell.materializer_auth import AuthProbe
from artagon_eval_core.shell.signal_abort import abort_on_signal
from artagon_eval_core.shell.trial_executor import (
    TrialDeps,
    TrialIdentity,
    TrialOutcome,
    TrialSession,
    TrialSpec,
    execute_trial,
    open_trial,
)
from artagon_eval_core.shell.workspace import remove_trial_layout, resolve_eval_base_dir
from artagon_eval_core.store.duckdb_query import DuckDbTraceStore

__all__ = ["CampaignDeps", "LiveCampaignService", "load_campaign_traces"]


@dataclass(frozen=True, slots=True)
class CampaignDeps:
    fs: fx.FilesystemPort
    runner: fx.SubprocessPort
    clock: fx.ClockPort
    scrubber: fx.SecretScrubberPort
    keyring: fx.KeyringPort | None
    env: Mapping[str, str]
    system_name: str
    operator_home: Path


def _trace_to_sample(
    trace: FourLayerTrialTrace, blocks_by_trial: Mapping[str, str]
) -> TrialScoreSample:
    trial = trace.trial
    block = trial.block_id.default_value(blocks_by_trial.get(trial.trial_id, "blk-0000"))
    return TrialScoreSample(
        trial_id=TrialId(trial.trial_id),
        block_id=BlockId(block),
        arm_id=ArmId(trial.arm_id),
        status=trial.status,
        exit_code=trial.exit_code,
        verified_success=trial.verified_success,
        judge_score=trial.judge_score,
        cassette_miss=trial.mcp_cassette_miss_count > 0,
    )


def _pin_binary(deps: CampaignDeps, cap: HarnessCapability) -> EvalResult[PinnedBinaryIdentity]:
    def measure(path: Path) -> EvalResult[PinnedBinaryIdentity]:
        try:
            real_path = path.resolve(strict=True)
            info = os.stat(real_path)
        except OSError:
            return Error(tamper("binary_stat_failed"))
        if not stat.S_ISREG(info.st_mode):
            return Error(tamper("binary_not_regular_file"))
        mode = "nix" if str(real_path).startswith("/nix/store/") else "host"
        return deps.fs.sha256_regular_file(real_path).map(
            lambda d: PinnedBinaryIdentity(
                real_binary=str(real_path),
                sha256=d,
                size=info.st_size,
                mtime_ns=info.st_mtime_ns,
                effective_pin_mode=mode,
            )
        )

    return deps.runner.which(cap.binary_name, path_env=deps.env.get("PATH")).bind(measure)


def _plan_slot(
    deps: CampaignDeps,
    session: TrialSession,
    request: RunRequest,
    slot: ScheduleSlot,
    arm: ResolvedArm,
    task: ProtocolTaskSpec,
) -> EvalResult[TrialSpec]:
    layout = session.layout
    host_env = HashTrieMap((k, v) for k, v in deps.env.items() if k in PASSTHROUGH_ENV_KEYS and v)
    timeout = float(request.manifest.budget.max_wall_seconds)
    identity = TrialIdentity(
        CampaignId(request.manifest.campaign_id),
        ArmId(arm.spec.arm_id),
        TaskId(task.task_id),
        arm.spec.harness,
        model=Some(arm.model),
        effort=arm.effort,
        block_id=Some(BlockId(slot.block_id)),
        split=task.split,
    )
    return load_capability(arm.spec.harness).bind(
        lambda cap: _pin_binary(deps, cap).bind(
            lambda binary: build_trial_plan(
                TrialPlanRequest(
                    trial_id=layout.trial_id,
                    prompt=task.prompt,
                    model=arm.model,
                    effort=arm.effort,
                    auth=arm.spec.auth,
                    binary=binary,
                    trial_root=str(layout.root),
                    home_dir=str(layout.home),
                    harness_home_dir=str(layout.harness_home),
                    shim_bin_dir=str(layout.shim_bin),
                    workspace_dir=str(layout.workspace),
                    trace_dir=str(layout.trace),
                    host_env=host_env,
                    host_env_names=frozenset(deps.env.keys()),
                    mcp_servers=tuple(arm.spec.mcp_servers.values()),
                    otlp_endpoint=session.otlp_endpoint,
                    extra_args=arm.spec.extra_argv,
                ),
                cap,
            ).map(lambda plan: TrialSpec(identity, plan, arm.spec.auth, timeout))
        )
    )


class LiveCampaignService:
    """Concrete `CampaignService` backed by shell executor and DuckDB/Parquet store."""

    def __init__(self, deps: CampaignDeps) -> None:
        self._deps = deps

    def _read_eval_token(self, token_name: str) -> EvalResult[str]:
        if isinstance(self._deps.keyring, PosixKeyringPort):
            return self._deps.keyring.read_eval_token(token_name)
        return Error(tamper("eval_token_unavailable"))

    def _resolve_api_key(self, ref: str) -> EvalResult[str]:
        if self._deps.keyring is None:
            return Error(tamper("keyring_unavailable"))
        return self._deps.keyring.resolve_api_key(ref)

    def _trial_deps(self, latch: CampaignAbortLatch) -> EvalResult[TrialDeps]:
        d = self._deps
        if d.keyring is None:
            return Error(tamper("keyring_unavailable"))
        probe = AuthProbe(d.env, d.system_name, d.operator_home, self._read_eval_token)
        mat = MaterializerDeps(d.fs, probe, self._resolve_api_key)
        return Ok(TrialDeps(d.fs, d.runner, d.clock, d.scrubber, d.keyring, mat, latch))

    def _run_slot(
        self,
        trial_deps: TrialDeps,
        base_dir: Path,
        request: RunRequest,
        slot: ScheduleSlot,
        arm: ResolvedArm,
        task: ProtocolTaskSpec,
    ) -> EvalResult[TrialOutcome]:
        fixture = (
            request.target.repo_root / task.fixture_path.value
            if task.fixture_path.is_some()
            else None
        )
        opened = open_trial(trial_deps, base_dir, slot.trial_id, fixture_src=fixture)
        if isinstance(opened, Error):
            return Error(opened.error)
        try:
            return execute_trial(
                trial_deps,
                opened.ok,
                lambda session: _plan_slot(self._deps, session, request, slot, arm, task),
            )
        finally:
            if not request.keep_workspaces:
                _ = remove_trial_layout(self._deps.fs, opened.ok.layout, base_dir)

    def _run_scheduled_slots(
        self,
        trial_deps: TrialDeps,
        base_dir: Path,
        request: RunRequest,
        slots: tuple[ScheduleSlot, ...],
    ) -> EvalResult[CampaignStatus]:
        arms: dict[str, ResolvedArm] = {str(arm.spec.arm_id): arm for arm in request.manifest.arms}
        tasks: dict[str, ProtocolTaskSpec] = {
            str(task.task_id): task for task in request.manifest.tasks
        }
        store = DuckDbTraceStore(scrubber=self._deps.scrubber)
        traces: list[FourLayerTrialTrace] = []
        for slot in slots:
            recorded = self._run_slot(
                trial_deps, base_dir, request, slot, arms[slot.arm_id], tasks[slot.task_id]
            ).bind(
                lambda out: store.write_trial_trace(request.campaign_dir, out.trace).map(
                    lambda _: out.trace
                )
            )
            if isinstance(recorded, Error):
                return Error(recorded.error)
            traces.append(recorded.ok)
        return store.compact_campaign(request.campaign_dir, tuple(traces)).map(
            lambda _: CampaignStatus(
                campaign_id=request.manifest.campaign_id,
                planned_trials=len(slots),
                recorded_traces=len(traces),
            )
        )

    def run(self, request: RunRequest) -> EvalResult[CampaignStatus]:
        """Execute scheduled headless trials; SIGINT/SIGTERM trips the latch (exit 8)."""
        preferred = request.target.work_dir or (request.campaign_dir / "work")
        latch = CampaignAbortLatch()
        latch.register_termination_hook(self._deps.runner.terminate_active_groups)
        with abort_on_signal(latch):
            status = build_abba_schedule(request.manifest).bind(
                lambda schedule: persist_model(
                    request.manifest, request.campaign_dir / "manifest.frozen.json"
                ).bind(
                    lambda _: self._trial_deps(latch).bind(
                        lambda td: resolve_eval_base_dir(
                            self._deps.fs, preferred=preferred, verify_ancestors=False
                        ).bind(
                            lambda base: self._run_scheduled_slots(
                                td, base, request, schedule.slots()
                            )
                        )
                    )
                )
            )
        # A signal during the last slot still means the campaign was interrupted.
        return status.bind(lambda done: latch.check().map(lambda _: done))

    def status(self, campaign_dir: Path) -> EvalResult[CampaignStatus]:
        """Load verified frozen manifest and count recorded traces."""
        return (
            load_model(campaign_dir / "manifest.frozen.json", FrozenManifest)
            .bind(verify_manifest)
            .bind(build_abba_schedule)
            .bind(
                lambda schedule: load_campaign_traces(campaign_dir, self._deps.scrubber).map(
                    lambda traces: CampaignStatus(
                        campaign_id=schedule.campaign_id,
                        planned_trials=len(schedule.slots()),
                        recorded_traces=len(traces),
                    )
                )
            )
        )

    def analyze_samples(
        self, campaign_dir: Path, manifest: FrozenManifest
    ) -> EvalResult[tuple[TrialScoreSample, ...]]:
        """Derive ITT score samples from recorded traces, falling back to `samples.json`."""
        traces = load_campaign_traces(campaign_dir, self._deps.scrubber)
        if isinstance(traces, Error):
            return Error(traces.error)
        if traces.ok:
            recorded = traces.ok

            def project(schedule: CampaignSchedule) -> tuple[TrialScoreSample, ...]:
                blocks = {slot.trial_id: slot.block_id for slot in schedule.slots()}
                return tuple(_trace_to_sample(trace, blocks) for trace in recorded)

            return build_abba_schedule(manifest).map(project)
        samples_path = campaign_dir / "samples.json"
        if not samples_path.is_file():
            return Error(invalid("missing_campaign_samples"))
        return load_model(samples_path, AnalysisSamples).map(lambda data: data.samples)
