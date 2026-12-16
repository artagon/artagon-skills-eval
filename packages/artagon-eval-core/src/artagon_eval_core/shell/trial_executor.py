"""Headless trial runner: layout, sink, materialize, spawn, diff, fuse, and classify."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from expression import NOTHING, Error, Some
from rpds import HashTrieMap

from artagon_eval_core.domain.auth import ApiKeyAuth
from artagon_eval_core.domain.errors import (
    BillingGuardError,
    EvalError,
    EvalResult,
    IsolationTamperError,
)
from artagon_eval_core.ports import effects as fx
from artagon_eval_core.runtime.latch import CampaignAbortLatch
from artagon_eval_core.shell import workspace as ws
from artagon_eval_core.shell.custody_dirfd import verify_root_fd
from artagon_eval_core.shell.materializer import MaterializedTrial, TrialStaging, materialize_trial
from artagon_eval_core.shell.materializer_shim import ShimContext, cleanup_secret_files
from artagon_eval_core.shell.trial_assembly import TrialOutcome, assemble_trial_outcome
from artagon_eval_core.shell.trial_fusion import (
    FusedLayers,
    FusionInput,
    TraceFusion,
    TrialIdentity,
    fuse_headless_trial,
)
from artagon_eval_core.shell.trial_session import TrialDeps, TrialSession, TrialSpec, open_trial
from artagon_eval_core.shell.workspace_snapshot import snapshot_trial_workspace, write_subject_logs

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


def _spawn(
    deps: TrialDeps, session: TrialSession, spec: TrialSpec, staged: MaterializedTrial
) -> EvalResult[fx.SubprocessResult]:
    """Project the keyring lease, add secrets to the child env only, and run the harness."""
    sink_env: dict[str, str] = {}
    if session.sink is not None:
        token = session.sink.bearer_token
        sink_env["OTEL_EXPORTER_OTLP_HEADERS"] = f"Authorization=Bearer%20{token}"
        deps.scrubber.register_exact_secrets((token,))
    deps.scrubber.register_exact_secrets(
        (*staged.registered_secrets, *(v for v in staged.secret_env.values() if v))
    )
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


def _trial_staging(deps: TrialDeps, session: TrialSession, spec: TrialSpec) -> TrialStaging:
    base = spec.staging or TrialStaging()
    if base.shim is not None:
        return base
    sink = session.sink
    shim = ShimContext(
        campaign_id=str(spec.identity.campaign_id),
        arm_id=str(spec.identity.arm_id),
        task_id=str(spec.identity.task_id),
        model=spec.identity.model.default_value(None),
        effort=spec.identity.effort.default_value(None),
        otlp_endpoint=sink.endpoint if sink is not None else None,
        otlp_bearer_token=sink.bearer_token if sink is not None else None,
        scrubber=deps.scrubber,
    )
    return replace(base, shim=shim)


def _run_staged_trial(
    deps: TrialDeps, session: TrialSession, spec: TrialSpec, staged: MaterializedTrial
) -> EvalResult[TrialOutcome]:
    layout = session.layout
    before = snapshot_trial_workspace(deps.fs, layout, session.root_fd)
    if isinstance(before, Error):
        return Error(before.error)
    started = deps.clock.wall_ns()
    ran = _spawn(deps, session, spec, staged)
    if isinstance(ran, Error):
        return Error(ran.error)
    result, ended = ran.ok, max(started, deps.clock.wall_ns())
    root_ok = verify_root_fd(
        layout.root, session.root_fd, subdirs=(layout.workspace.name, layout.trace.name)
    )
    if isinstance(root_ok, Error):
        deps.latch.trip(root_ok.error)
        return Error(root_ok.error)
    after = write_subject_logs(deps.fs, deps.scrubber, layout, session.root_fd, result).bind(
        lambda _: snapshot_trial_workspace(deps.fs, layout, session.root_fd)
    )
    if isinstance(after, Error):
        return Error(after.error)
    diffs = ws.diff_snapshots(layout.trial_id, before.ok, after.ok)
    fin = FusionInput(
        layout=layout,
        plan=spec.plan,
        result=result,
        shim_staged=staged.shim_staged,
        hook_hmac_key_hex=staged.hook_hmac_key_hex,
        root_fd=session.root_fd,
    )
    fused = (
        fuse_headless_trial(
            fin, spec.identity, spec.auth.auth_mode, (started, ended), diffs, deps.scrubber
        )
        if spec.fusion is None
        else spec.fusion(fin)
    )
    spans_seen = 0 if session.sink is None else session.sink.record_count
    return fused.bind(
        lambda layers: assemble_trial_outcome(
            trial_id=layout.trial_id,
            identity=spec.identity,
            auth_mode=spec.auth.auth_mode,
            max_cassette_misses=spec.max_cassette_misses,
            spans_seen=spans_seen,
            scrubber=deps.scrubber,
            window=(started, ended, result),
            rows=(layers, diffs),
        )
    )


def _trip_if_fatal(latch: CampaignAbortLatch, error: EvalError | None) -> None:
    if isinstance(error, (BillingGuardError, IsolationTamperError)):
        latch.trip(error)


def _cleanup_secrets(
    deps: TrialDeps,
    session: TrialSession,
    secret_files: tuple[Path, ...],
    prior: EvalError | None = None,
) -> EvalResult[None]:
    res = cleanup_secret_files(
        session.layout.root,
        secret_files,
        root_fd=session.root_fd,
        prior_error=prior,
        scrubber=deps.scrubber,
    )
    if isinstance(res, Error):
        deps.latch.trip(res.error)
    return res


def run_trial(deps: TrialDeps, session: TrialSession, spec: TrialSpec) -> EvalResult[TrialOutcome]:
    """Materialize, snapshot, spawn, diff, classify; a billing or isolation error trips the latch."""
    staged = deps.latch.check().bind(
        lambda _: materialize_trial(
            deps.materializer,
            spec.plan,
            spec.auth,
            session.layout,
            _trial_staging(deps, session, spec),
        )
    )
    if isinstance(staged, Error):
        _trip_if_fatal(deps.latch, staged.error)
        return Error(staged.error)
    try:
        outcome_res = _run_staged_trial(deps, session, spec, staged.ok)
    except BaseException as exc:
        cleaned = _cleanup_secrets(deps, session, staged.ok.secret_files)
        if isinstance(cleaned, Error):
            exc.add_note(f"secret_cleanup_failed:{cleaned.error.reason_code}")
        raise
    prior = outcome_res.error if isinstance(outcome_res, Error) else None
    _trip_if_fatal(deps.latch, prior)
    cleaned = _cleanup_secrets(deps, session, staged.ok.secret_files, prior=prior)
    return Error(cleaned.error) if isinstance(cleaned, Error) else outcome_res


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
