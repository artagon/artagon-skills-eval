"""`SIGINT`/`SIGTERM` campaign abort that cannot deadlock on the latch.

Python runs a signal handler on the main thread between two bytecodes. The main thread can
hold the non-reentrant `CampaignAbortLatch` lock, or the subprocess-port lock, at that moment.
A handler that calls `latch.trip` then waits for a lock that its own thread holds. So the
handler here never touches the latch. `signal.set_wakeup_fd` makes the C-level handler write
the signal number to a pipe, and a short-lived daemon thread reads the pipe and trips the latch.
"""

from __future__ import annotations

import os
import signal
import threading
from collections.abc import Callable, Generator
from contextlib import contextmanager
from types import FrameType
from typing import Final

from artagon_eval_core.domain.errors import EvalError, MultiplexerError
from artagon_eval_core.domain.primitives import static_redacted_literal
from artagon_eval_core.runtime.latch import CampaignAbortLatch

__all__ = ["ABORT_SIGNALS", "abort_on_signal", "signal_interrupted"]

ABORT_SIGNALS: Final[tuple[signal.Signals, ...]] = (signal.SIGINT, signal.SIGTERM)
_JOIN_SECONDS: Final[float] = 5.0

type _Handler = Callable[[int, FrameType | None], object] | int | None


def signal_interrupted() -> EvalError:
    """Operator interrupt: runner infrastructure stopped the campaign (exit 8, never exit 1)."""
    return MultiplexerError(
        reason_code="signal_interrupted",
        message=static_redacted_literal("Campaign interrupted by a termination signal"),
    )


def _watch(read_fd: int, wanted: frozenset[int], trip: Callable[[], None]) -> None:
    """Block on the wakeup pipe; trip once for the first abort signal, stop at end-of-file."""
    while True:
        try:
            data = os.read(read_fd, 1)
        except OSError:
            return
        if not data:
            return
        if data[0] in wanted:
            trip()
            return


def _restore_defaults(_signum: int, _frame: FrameType | None) -> None:
    """Python-level handler: hand-off only. A second signal then takes the default action."""
    for signum in ABORT_SIGNALS:
        _ = signal.signal(signum, signal.SIG_DFL)


def _restore(previous: dict[signal.Signals, _Handler]) -> None:
    for signum, handler in previous.items():
        # `None` means the old handler was not installed from Python; the default is the
        # closest state that `signal.signal` can express.
        _ = signal.signal(signum, signal.SIG_DFL if handler is None else handler)


@contextmanager
def abort_on_signal(latch: CampaignAbortLatch) -> Generator[None]:
    """Trip `latch` with `signal_interrupted()` on the first `SIGINT` or `SIGTERM`.

    Handlers are installed only on the main thread (`signal.signal` raises elsewhere); off
    the main thread this is a no-op. The previous handlers and wakeup descriptor are restored
    on exit. The latch runs its termination hooks on the watcher thread, never in a handler.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    read_fd, write_fd = os.pipe()
    os.set_blocking(write_fd, False)
    watcher = threading.Thread(
        target=_watch,
        args=(read_fd, frozenset(ABORT_SIGNALS), lambda: latch.trip(signal_interrupted())),
        name="campaign-signal-abort",
        daemon=True,
    )
    previous: dict[signal.Signals, _Handler] = {}
    old_wakeup = signal.set_wakeup_fd(write_fd, warn_on_full_buffer=False)
    try:
        watcher.start()
        for signum in ABORT_SIGNALS:
            previous[signum] = signal.signal(signum, _restore_defaults)
        yield
    finally:
        _restore(previous)
        _ = signal.set_wakeup_fd(old_wakeup)
        os.close(write_fd)  # end-of-file stops a watcher that saw no signal
        watcher.join(_JOIN_SECONDS)
        if not watcher.is_alive():
            os.close(read_fd)
