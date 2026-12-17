"""Bounded, process-group-isolated subprocess runner for the Python DSL worker."""

from __future__ import annotations

import os
import selectors
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import IO, Final

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.shell._fs_io import DEFAULT_MAX_READ_BYTES

WORKER_MAX_STDERR_BYTES: Final[int] = 64 * 1024
_READ_CHUNK_BYTES: Final[int] = 8192


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkerProcessOutcome:
    """Bounded outcome collected from one isolated Python DSL worker invocation."""

    returncode: int
    stdout_bytes: bytes
    stderr_bytes: bytes


def _safe_close_pipe(pipe: IO[bytes] | None) -> None:
    if pipe is None or pipe.closed:
        return
    try:
        pipe.close()
    except OSError:
        return


def _kill_proc_fallback(proc: subprocess.Popen[bytes]) -> bool:
    try:
        proc.kill()
    except OSError:
        return False
    return True


def _wait_leader_unreaped(proc: subprocess.Popen[bytes], deadline: float) -> None:
    """Wait until the group leader exits WITHOUT reaping it so its PGID stays reserved.

    Note: CPython 3.12 on macOS does not expose ``os.waitid``; on that platform this helper
    returns immediately after EOF on stdout/stderr so the subsequent process-group sweep runs
    before ``proc.wait()`` reaps the leader.
    """
    if not hasattr(os, "waitid"):
        return
    while True:
        try:
            info = os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOWAIT | os.WNOHANG)
        except ChildProcessError:
            return
        if info is not None:
            return
        if time.monotonic() >= deadline:
            raise DomainError(
                "Python DSL worker exceeded wall-clock timeout",
                exit_code=ExitCode.POLICY,
                reason_code=ReasonCode.POLICY_VIOLATION,
            )
        time.sleep(0.01)


def _kill_pgroup_quiet(pid: int) -> None:
    try:
        os.killpg(pid, signal.SIGKILL)
    except OSError:
        return


def _terminate_process_group(proc: subprocess.Popen[bytes]) -> None:
    # Signal the owned process group unconditionally BEFORE reaping `proc`.
    # Because `start_new_session=True` sets `pgid == proc.pid`, the leader PID cannot
    # be recycled until `proc.wait()` reaps it, so signaling `-pgid` kills surviving
    # forked descendants even when the group leader has already exited into zombie state.
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        if proc.poll() is None:
            _ = _kill_proc_fallback(proc)
    _safe_close_pipe(proc.stdin)
    _safe_close_pipe(proc.stdout)
    _safe_close_pipe(proc.stderr)
    try:
        _ = proc.wait(timeout=1.0)
    except (OSError, subprocess.TimeoutExpired):
        return


def _drain_stream_chunk(
    sel: selectors.BaseSelector,
    stream: IO[bytes],
    buf: bytearray,
    *,
    max_bytes: int,
    overflow_msg: str,
) -> None:
    try:
        chunk = os.read(stream.fileno(), _READ_CHUNK_BYTES)
    except BlockingIOError:
        return
    except OSError:
        chunk = b""
    if not chunk:
        _ = sel.unregister(stream)
        _safe_close_pipe(stream)
        return
    buf.extend(chunk)
    if len(buf) > max_bytes:
        raise DomainError(
            overflow_msg,
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )


def _write_stdin_chunk(
    sel: selectors.BaseSelector,
    stream: IO[bytes],
    payload: memoryview,
    offset: int,
) -> int:
    try:
        written = os.write(stream.fileno(), payload[offset : offset + _READ_CHUNK_BYTES])
    except BlockingIOError:
        return offset
    except OSError:
        _ = sel.unregister(stream)
        _safe_close_pipe(stream)
        return len(payload)
    next_offset = offset + written
    if next_offset >= len(payload):
        _ = sel.unregister(stream)
        _safe_close_pipe(stream)
    return next_offset


def _register_pipes(
    sel: selectors.BaseSelector,
    proc: subprocess.Popen[bytes],
    payload: bytes,
) -> tuple[IO[bytes], IO[bytes], IO[bytes]]:
    if proc.stdin is None or proc.stdout is None or proc.stderr is None:
        raise DomainError(
            "Python DSL worker pipes were not initialized",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.IO_CONFIG_ERROR,
        )
    os.set_blocking(proc.stdin.fileno(), False)
    os.set_blocking(proc.stdout.fileno(), False)
    os.set_blocking(proc.stderr.fileno(), False)
    if payload:
        _ = sel.register(proc.stdin, selectors.EVENT_WRITE)
    else:
        _safe_close_pipe(proc.stdin)
    _ = sel.register(proc.stdout, selectors.EVENT_READ)
    _ = sel.register(proc.stderr, selectors.EVENT_READ)
    return proc.stdin, proc.stdout, proc.stderr


def _pump_streams(
    sel: selectors.BaseSelector,
    stdin_pipe: IO[bytes],
    stdout_pipe: IO[bytes],
    stderr_pipe: IO[bytes],
    *,
    payload: bytes,
    deadline: float,
    max_stdout_bytes: int,
    max_stderr_bytes: int,
) -> tuple[bytes, bytes]:
    view = memoryview(payload)
    stdin_offset = 0
    stdout_buf = bytearray()
    stderr_buf = bytearray()
    while sel.get_map():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise DomainError(
                "Python DSL worker exceeded wall-clock timeout",
                exit_code=ExitCode.POLICY,
                reason_code=ReasonCode.POLICY_VIOLATION,
            )
        events = sel.select(timeout=min(remaining, 0.25))
        for key, _ in events:
            if key.fileobj is stdin_pipe:
                stdin_offset = _write_stdin_chunk(sel, stdin_pipe, view, stdin_offset)
            elif key.fileobj is stdout_pipe:
                _drain_stream_chunk(
                    sel,
                    stdout_pipe,
                    stdout_buf,
                    max_bytes=max_stdout_bytes,
                    overflow_msg="Python DSL worker payload exceeded maximum wire byte limit",
                )
            elif key.fileobj is stderr_pipe:
                _drain_stream_chunk(
                    sel,
                    stderr_pipe,
                    stderr_buf,
                    max_bytes=max_stderr_bytes,
                    overflow_msg="Python DSL worker stderr exceeded maximum byte limit",
                )
    return bytes(stdout_buf), bytes(stderr_buf)


def run_bounded_dsl_worker(
    worker_module: str,
    request_json: str,
    *,
    timeout_sec: float,
    max_stdout_bytes: int = DEFAULT_MAX_READ_BYTES,
    max_stderr_bytes: int = WORKER_MAX_STDERR_BYTES,
) -> WorkerProcessOutcome:
    """Spawn `python3 -P -I -B -m <worker_module>` in its own session with bounded I/O pipes."""
    payload = request_json.encode("utf-8")
    deadline = time.monotonic() + timeout_sec
    proc = subprocess.Popen(  # noqa: S603  # nosec B603
        [sys.executable, "-P", "-I", "-B", "-m", worker_module],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={},
        start_new_session=True,
        close_fds=True,
    )
    sel = selectors.DefaultSelector()
    try:
        stdin_pipe, stdout_pipe, stderr_pipe = _register_pipes(sel, proc, payload)
        stdout_bytes, stderr_bytes = _pump_streams(
            sel,
            stdin_pipe,
            stdout_pipe,
            stderr_pipe,
            payload=payload,
            deadline=deadline,
            max_stdout_bytes=max_stdout_bytes,
            max_stderr_bytes=max_stderr_bytes,
        )
        _wait_leader_unreaped(proc, deadline)
        # Reap-safe group sweep: kill any detached/background children still in the worker's
        # process group before `proc.wait()` releases the leader PID back to the OS (F8 / R2-3).
        _kill_pgroup_quiet(proc.pid)
        wait_left = max(0.05, deadline - time.monotonic())
        try:
            returncode = proc.wait(timeout=wait_left)
        except subprocess.TimeoutExpired as exc:
            raise DomainError(
                "Python DSL worker exceeded wall-clock timeout",
                exit_code=ExitCode.POLICY,
                reason_code=ReasonCode.POLICY_VIOLATION,
            ) from exc
        return WorkerProcessOutcome(
            returncode=returncode,
            stdout_bytes=stdout_bytes,
            stderr_bytes=stderr_bytes,
        )
    except BaseException:
        _terminate_process_group(proc)
        raise
    finally:
        sel.close()
        if proc.poll() is None:
            _terminate_process_group(proc)


__all__ = [
    "WORKER_MAX_STDERR_BYTES",
    "WorkerProcessOutcome",
    "run_bounded_dsl_worker",
]
