"""Concrete `SubprocessPort` and `ClockPort`: process-group isolation and bounded capture.

A child runs in its own session, so a timeout or a campaign abort signals the whole process
group (`SIGTERM`, then `SIGKILL` after a grace period). Output goes to unlinked temp files, not
pipes: a chatty child cannot deadlock the parent, and at most `max_output_bytes` are read back.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Final

from expression import Error, Ok

from artagon_eval_core.domain.errors import EvalError, EvalResult, MultiplexerError
from artagon_eval_core.domain.primitives import static_redacted_literal
from artagon_eval_core.ports.effects import (
    ClockPort,
    SubprocessPort,
    SubprocessRequest,
    SubprocessResult,
)
from artagon_eval_core.shell.custody_fs import tamper

__all__ = ["TIMEOUT_RETURNCODE", "PosixSubprocessPort", "SystemClockPort"]

TIMEOUT_RETURNCODE: Final[int] = 124
_TRUNCATION_MARK: Final[str] = "\n[output truncated]\n"
_REAP_POLL_SECONDS: Final[float] = 0.02

type _Process = subprocess.Popen[bytes]


def _unavailable(reason_code: str) -> EvalError:
    """Runner infrastructure failure (exit 8): the executable is missing or did not start."""
    return MultiplexerError(
        reason_code=reason_code,
        message=static_redacted_literal("Executable could not be found or started"),
    )


def _read_bounded(handle: IO[bytes], limit: int) -> str:
    _ = handle.seek(0)
    data = handle.read(limit + 1)
    text = data[:limit].decode("utf-8", "replace")
    return text + _TRUNCATION_MARK if len(data) > limit else text


def _signal_group(process: _Process, signum: int, *, own_group: bool) -> bool:
    """Signal the child's process group; return False when no live member took the signal.

    A child that already exited is not an error. Darwin answers `EPERM`, not `ESRCH`, for a
    group that holds only zombies (the leader exited and is not yet reaped), so
    `PermissionError` also means "no live member"; the leader is then signaled directly.
    """
    try:
        if own_group:
            os.killpg(process.pid, signum)
        else:
            process.send_signal(signum)
    except ProcessLookupError:
        return False
    except PermissionError:
        return _signal_leader(process, signum)
    return True


def _signal_leader(process: _Process, signum: int) -> bool:
    try:
        process.send_signal(signum)  # `Popen` skips a leader that is already reaped
    except (ProcessLookupError, PermissionError):
        return False
    return process.returncode is None


class SystemClockPort(ClockPort):
    """Real wall and monotonic clocks."""

    def wall_ns(self) -> int:
        return time.time_ns()

    def mono_ns(self) -> int:
        return time.monotonic_ns()

    def utc_now(self) -> datetime:
        return datetime.now(UTC)


class PosixSubprocessPort(SubprocessPort):
    """Run argv lists without a shell; every live child is tracked for abort termination."""

    def __init__(self, *, max_output_bytes: int = 8_388_608, grace_seconds: float = 2.0) -> None:
        self._max_output = max_output_bytes
        self._grace = grace_seconds
        self._lock = threading.Lock()
        self._active: dict[int, tuple[_Process, bool]] = {}

    def which(self, executable: str, *, path_env: str | None = None) -> EvalResult[Path]:
        found = shutil.which(executable, path=path_env) if executable else None
        if found is None:
            return Error(_unavailable("executable_missing"))
        return Ok(Path(os.path.abspath(found)))

    def terminate_active_groups(self) -> int:
        """`SIGTERM` every tracked group, then `SIGKILL` what survives the grace period."""
        with self._lock:
            active = tuple(self._active.values())
        for process, own_group in active:
            _ = _signal_group(process, signal.SIGTERM, own_group=own_group)
        deadline = time.monotonic() + self._grace
        for process, own_group in active:
            try:
                _ = process.wait(max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                _ = _signal_group(process, signal.SIGKILL, own_group=own_group)
        return len(active)

    def _stop(self, process: _Process, *, own_group: bool) -> None:
        _ = _signal_group(process, signal.SIGTERM, own_group=own_group)
        try:
            _ = process.wait(self._grace)
        except subprocess.TimeoutExpired:
            _ = _signal_group(process, signal.SIGKILL, own_group=own_group)
            _ = process.wait()

    def _reap_group(self, process: _Process) -> None:
        """Stop what the leader left in its group: `SIGTERM`, a grace period, then `SIGKILL`.

        Runs on every exit path. When the group is already empty, the first signal reports
        no live member and this returns at once, so a clean exit pays no delay.
        """
        for signum in (signal.SIGTERM, signal.SIGKILL):
            if not _signal_group(process, signum, own_group=True):
                return
            deadline = time.monotonic() + self._grace
            while time.monotonic() < deadline:
                _ = process.poll()  # reap the leader so that it cannot hold the group open
                if not _signal_group(process, 0, own_group=True):
                    return
                time.sleep(_REAP_POLL_SECONDS)

    def _wait(self, process: _Process, request: SubprocessRequest) -> tuple[int, bool]:
        own_group = request.new_process_group
        with self._lock:
            self._active[process.pid] = (process, own_group)
        try:
            return process.wait(request.timeout_seconds), False
        except subprocess.TimeoutExpired:
            self._stop(process, own_group=own_group)
            return TIMEOUT_RETURNCODE, True
        finally:
            if own_group:
                self._reap_group(process)
            with self._lock:
                _ = self._active.pop(process.pid, None)

    def _spawn(
        self, request: SubprocessRequest, stdin: IO[bytes], out: IO[bytes], err: IO[bytes]
    ) -> EvalResult[_Process]:
        try:
            process = subprocess.Popen(  # noqa: S603 - argv list, never a shell string
                request.argv,
                cwd=request.cwd,
                env=dict(request.env.items()),
                stdin=stdin,
                stdout=out,
                stderr=err,
                start_new_session=request.new_process_group,
            )
        except (OSError, ValueError, subprocess.SubprocessError):
            return Error(_unavailable("subprocess_spawn_failed"))
        return Ok(process)

    def run(self, request: SubprocessRequest) -> EvalResult[SubprocessResult]:
        """Run to completion or timeout; a timeout returns code 124 with `timed_out=True`."""
        if not request.argv or any("\0" in arg for arg in request.argv):
            return Error(tamper("invalid_subprocess_argv"))
        started = time.monotonic()
        with (
            tempfile.TemporaryFile() as stdin,
            tempfile.TemporaryFile() as out,
            tempfile.TemporaryFile() as err,
        ):
            _ = stdin.write(request.stdin_text.default_value("").encode("utf-8"))
            _ = stdin.seek(0)
            spawned = self._spawn(request, stdin, out, err)
            if isinstance(spawned, Error):
                return Error(spawned.error)
            returncode, timed_out = self._wait(spawned.ok, request)
            return Ok(
                SubprocessResult(
                    returncode=returncode,
                    stdout=_read_bounded(out, self._max_output),
                    stderr=_read_bounded(err, self._max_output),
                    timed_out=timed_out,
                    duration_ms=(time.monotonic() - started) * 1000.0,
                )
            )
