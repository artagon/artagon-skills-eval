"""Atomic campaign cancellation and CLI launch admission."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import ExitStack
from threading import Lock

from expression import Error, Ok

from artagon_eval_core.domain.errors import (
    BillingGuardError,
    EvalError,
    EvalResult,
    SchemaUsageError,
)
from artagon_eval_core.domain.primitives import NonNegInt, static_redacted_literal


class CampaignAbortLatch:
    """Keep the first failure and terminate registered groups outside the lock."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._reason: EvalError | None = None
        self._hooks: list[Callable[[], NonNegInt]] = []

    @property
    def is_tripped(self) -> bool:
        with self._lock:
            return self._reason is not None

    def register_termination_hook(self, hook: Callable[[], NonNegInt]) -> None:
        with self._lock:
            if self._reason is None:
                self._hooks.append(hook)
                return
        _ = hook()

    def trip(self, reason: EvalError) -> None:
        with self._lock:
            if self._reason is not None:
                return
            self._reason = reason
            hooks, self._hooks = self._hooks, []
        with ExitStack() as cleanup:
            for hook in reversed(hooks):
                _ = cleanup.callback(hook)

    def check(self) -> EvalResult[None]:
        with self._lock:
            if self._reason is not None:
                return Error(self._reason)
            return Ok(None)


class LaunchBudget:
    def __init__(self, max_cli_launches: NonNegInt) -> None:
        if type(max_cli_launches) is not int or max_cli_launches < 0:
            msg = "max_cli_launches must be a nonnegative integer"
            raise ValueError(msg)
        self._lock = Lock()
        self._remaining = max_cli_launches

    @property
    def remaining(self) -> NonNegInt:
        with self._lock:
            return self._remaining

    def consume(self, count: int = 1) -> EvalResult[NonNegInt]:
        if type(count) is not int or count < 1:
            return Error(
                SchemaUsageError(
                    reason_code="invalid_launch_count",
                    message=static_redacted_literal("Launch count must be a positive integer"),
                )
            )
        with self._lock:
            if count > self._remaining:
                return Error(
                    BillingGuardError(
                        reason_code="launch_budget_exhausted",
                        message=static_redacted_literal("Campaign CLI launch budget exhausted"),
                    )
                )
            self._remaining -= count
            return Ok(self._remaining)
