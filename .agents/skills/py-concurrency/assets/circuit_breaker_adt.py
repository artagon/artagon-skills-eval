"""Pure functional CircuitBreaker ADT, single-flight probe gate, and AsyncExitStack bundle."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager, AsyncExitStack
from dataclasses import dataclass
from enum import StrEnum
from types import TracebackType
from typing import Final, Literal, Protocol, Self, assert_never, final


class PermitDecision(StrEnum):
    """Decision returned when evaluating whether an outbound call may proceed."""

    ALLOW = "allow"
    ALLOW_PROBE = "allow_probe"
    REJECT_OPEN = "reject_open"
    REJECT_PROBE_IN_FLIGHT = "reject_probe_in_flight"


@dataclass(frozen=True, slots=True, kw_only=True)
class CircuitPolicy:
    """Immutable threshold and cooldown configuration for a circuit breaker."""

    failure_threshold: int = 5
    recovery_seconds: float = 30.0

    def __post_init__(self) -> None:
        if isinstance(self.failure_threshold, bool) or self.failure_threshold < 1:
            msg = "failure_threshold must be an integer >= 1"
            raise ValueError(msg)
        if isinstance(self.recovery_seconds, bool) or self.recovery_seconds <= 0.0:
            msg = "recovery_seconds must be > 0.0"
            raise ValueError(msg)


@dataclass(frozen=True, slots=True, kw_only=True)
class ClosedCircuit:
    """Normal operating state counting consecutive transient failures."""

    kind: Literal["closed"] = "closed"
    consecutive_failures: int = 0


@dataclass(frozen=True, slots=True, kw_only=True)
class OpenCircuit:
    """Tripped state rejecting calls until recovery_seconds elapses."""

    kind: Literal["open"] = "open"
    opened_at_monotonic: float


@dataclass(frozen=True, slots=True, kw_only=True)
class HalfOpenCircuit:
    """Recovery state permitting exactly one in-flight probe request."""

    kind: Literal["half_open"] = "half_open"
    probe_in_flight: bool = False


type CircuitState = ClosedCircuit | OpenCircuit | HalfOpenCircuit

INITIAL_CIRCUIT_STATE: Final[CircuitState] = ClosedCircuit()


@final
class CircuitOpenError(RuntimeError):
    """Raised when the circuit rejects a call before touching the network."""

    def __init__(self, decision: PermitDecision) -> None:
        self.decision = decision
        super().__init__(f"circuit rejected outbound call: {decision.value}")


def acquire_circuit_permit(
    state: CircuitState,
    policy: CircuitPolicy,
    *,
    now_monotonic: float,
) -> tuple[CircuitState, PermitDecision]:
    """Transition circuit state purely before an outbound call."""
    match state:
        case ClosedCircuit():
            return state, PermitDecision.ALLOW
        case OpenCircuit(opened_at_monotonic=opened_at):
            if now_monotonic - opened_at >= policy.recovery_seconds:
                return HalfOpenCircuit(probe_in_flight=True), PermitDecision.ALLOW_PROBE
            return state, PermitDecision.REJECT_OPEN
        case HalfOpenCircuit(probe_in_flight=in_flight):
            if in_flight:
                return state, PermitDecision.REJECT_PROBE_IN_FLIGHT
            return HalfOpenCircuit(probe_in_flight=True), PermitDecision.ALLOW_PROBE
    assert_never(state)


def record_circuit_outcome(
    state: CircuitState,
    policy: CircuitPolicy,
    *,
    succeeded: bool,
    now_monotonic: float,
) -> CircuitState:
    """Transition circuit state purely after a completed or failed call."""
    if succeeded:
        return INITIAL_CIRCUIT_STATE
    match state:
        case ClosedCircuit(consecutive_failures=failures):
            updated = failures + 1
            if updated >= policy.failure_threshold:
                return OpenCircuit(opened_at_monotonic=now_monotonic)
            return ClosedCircuit(consecutive_failures=updated)
        case OpenCircuit() | HalfOpenCircuit():
            return OpenCircuit(opened_at_monotonic=now_monotonic)
    assert_never(state)


class MonotonicClockPort(Protocol):
    """Injectable monotonic clock port for deterministic resilience tests."""

    def monotonic(self) -> float: ...


@final
class AsyncCircuitBreakerGate:
    """Imperative-shell async coordinator wrapping the pure CircuitState algebra."""

    __slots__ = ("_clock", "_lock", "_policy", "_state")

    def __init__(self, policy: CircuitPolicy, clock: MonotonicClockPort) -> None:
        self._policy = policy
        self._clock = clock
        self._state: CircuitState = INITIAL_CIRCUIT_STATE
        self._lock = asyncio.Lock()

    @property
    def current_state(self) -> CircuitState:
        return self._state

    async def call[T](
        self,
        operation: Callable[[], Awaitable[T]],
        *,
        transient_errors: tuple[type[Exception], ...] = (ConnectionError, TimeoutError),
    ) -> T:
        """Execute operation under single-flight HALF_OPEN protection."""
        async with self._lock:
            now = self._clock.monotonic()
            next_state, decision = acquire_circuit_permit(
                self._state, self._policy, now_monotonic=now
            )
            self._state = next_state
        if decision not in (PermitDecision.ALLOW, PermitDecision.ALLOW_PROBE):
            raise CircuitOpenError(decision)
        try:
            result = await operation()
        except transient_errors:
            await self._finish_attempt(succeeded=False)
            raise
        except BaseException:
            if decision is PermitDecision.ALLOW_PROBE:
                await self._release_cancelled_probe()
            raise
        await self._finish_attempt(succeeded=True)
        return result

    async def _finish_attempt(self, *, succeeded: bool) -> None:
        async with self._lock:
            self._state = record_circuit_outcome(
                self._state,
                self._policy,
                succeeded=succeeded,
                now_monotonic=self._clock.monotonic(),
            )

    async def _release_cancelled_probe(self) -> None:
        async with self._lock:
            if isinstance(self._state, HalfOpenCircuit):
                self._state = HalfOpenCircuit(probe_in_flight=False)


class ShardSessionPort(Protocol):
    """Async shard connection contract managed via AsyncExitStack."""

    async def ping_shard(self) -> str: ...


@final
class ManagedShardCluster:
    """Demonstrates AsyncExitStack.pop_all() partial-initialization rollback."""

    __slots__ = ("_connect", "_hosts", "_sessions", "_stack")

    def __init__(
        self,
        hosts: Sequence[str],
        connect: Callable[[str], AbstractAsyncContextManager[ShardSessionPort]],
    ) -> None:
        self._hosts = tuple(hosts)
        self._connect = connect
        self._sessions: tuple[ShardSessionPort, ...] = ()
        self._stack: AsyncExitStack | None = None

    async def __aenter__(self) -> Self:
        async with AsyncExitStack() as temp_stack:
            opened = [await temp_stack.enter_async_context(self._connect(h)) for h in self._hosts]
            self._sessions = tuple(opened)
            self._stack = temp_stack.pop_all()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        del exc_type, exc_val, exc_tb
        if self._stack is not None:
            stack = self._stack
            self._stack = None
            await stack.aclose()

    async def ping_all_concurrently(self, *, timeout_seconds: float = 5.0) -> tuple[str, ...]:
        """Fan out across acquired shard sessions with bounded TaskGroup deadlines."""
        async with asyncio.timeout(timeout_seconds):
            async with asyncio.TaskGroup() as group:
                tasks = [group.create_task(sess.ping_shard()) for sess in self._sessions]
        return tuple(task.result() for task in tasks)
