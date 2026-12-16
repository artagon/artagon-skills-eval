"""Open trial session lifecycle: 0700 layout, pinned root dirfd, fixtures, and OTLP sink."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from expression import NOTHING, Error, Ok, Option, Some

from artagon_eval_core.domain.auth import ApiKeyAuth, SubscriptionAuth
from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.planner_models import TrialPlan
from artagon_eval_core.ports import effects as fx
from artagon_eval_core.runtime.latch import CampaignAbortLatch
from artagon_eval_core.shell import workspace as ws
from artagon_eval_core.shell.custody_dirfd import OwnedDirFd, open_root_fd
from artagon_eval_core.shell.materializer import MaterializerDeps, TrialStaging
from artagon_eval_core.shell.otlp_sink import OtlpSink, start_otlp_sink
from artagon_eval_core.shell.trial_fusion import TraceFusion, TrialIdentity

__all__ = ["TrialDeps", "TrialSession", "TrialSpec", "open_trial"]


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
    """Open trial resources: the 0700 layout, pinned root dirfd, fixtures, and the OTLP sink."""

    layout: ws.TrialLayout
    quarantined: tuple[str, ...] = ()
    sink: OtlpSink | None = None
    _root_fd: OwnedDirFd | None = None

    @property
    def root_fd(self) -> int | None:
        return None if self._root_fd is None else self._root_fd.fd

    @property
    def otlp_endpoint(self) -> Option[str]:
        return NOTHING if self.sink is None else Some(self.sink.endpoint)

    def close(self) -> None:
        try:
            if self.sink is not None:
                self.sink.close()
        finally:
            if self._root_fd is not None:
                self._root_fd.close()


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
        pinned = open_root_fd(base, str(layout.trial_id))
        if isinstance(pinned, Error):
            return Error(pinned.error)
        holder = OwnedDirFd(pinned.ok)
        transferred = False
        try:
            staged = ws.stage_fixture(fixture_src, layout)
            if isinstance(staged, Error):
                return Error(staged.error)
            if not enable_otlp:
                session = TrialSession(layout=layout, quarantined=staged.ok, _root_fd=holder)
                transferred = True
                return Ok(session)
            started = start_otlp_sink(trace_dir=layout.trace, scrubber=deps.scrubber)
            if isinstance(started, Error):
                return Error(started.error)
            session = TrialSession(
                layout=layout, quarantined=staged.ok, sink=started.ok, _root_fd=holder
            )
            transferred = True
            return Ok(session)
        finally:
            if not transferred:
                holder.close()

    made = deps.latch.check().bind(lambda _: ws.create_trial_layout(deps.fs, base, trial_id))
    opened = made.bind(start)
    if isinstance(made, Ok) and isinstance(opened, Error):
        return ws.remove_trial_layout(deps.fs, made.ok, base).bind(lambda _: opened)
    return opened
