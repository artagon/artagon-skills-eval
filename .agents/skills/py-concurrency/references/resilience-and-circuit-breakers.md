# Resilience Policies, `Retry-After` Budgets & Pure `CircuitBreaker` ADTs

Production fault-tolerance patterns for external network boundaries: `stamina` and `tenacity` jittered retries, HTTP `Retry-After` budget enforcement, `Idempotency-Key` prerequisites, PEP 695 `fail_safe_async` factories, and single-flight algebraic circuit breakers.

## 1. Retry Rules: Allowlists, Single Layer, and `Idempotency-Key`

1. **Allowlist transient faults only:** Retry `ConnectionError`, `TimeoutError`, `httpx.TransportError`, or HTTP `{429, 502, 503, 504}`. Never retry `ValueError`, `ValidationError`, `400`/`401`/`403`/`404`/`422`, or `BaseException` (`CancelledError`, `KeyboardInterrupt`, `SystemExit`; see `py-errors`).
2. **Retry at one layer:** Disable SDK-internal retries (`transport = httpx.AsyncHTTPTransport(retries=0)`) when applying `@stamina.retry` or `@tenacity.retry` so attempts never multiply (`4 * 4 = 16`).
3. **Require `Idempotency-Key` on mutating verbs:** `GET`, `HEAD`, `OPTIONS`, `PUT`, and `DELETE` are HTTP-idempotent; **never** retry `POST` or `PATCH` unless the request carries a deterministic `Idempotency-Key` header (`py-durable-jobs`).
4. **Always pass explicit socket timeouts (`conc-require-network-timeout`):**

```python antipattern rule=conc-require-network-timeout
resp = httpx.post("https://api.example.com/v1/charges", json={"amount_cents": 500})
```

## 2. `stamina` Retries with `Retry-After` Capped by Outer SLA Budget

Upstream `429` or `503` responses frequently return `Retry-After: 3600`. Blindly sleeping for an hour pins worker slots and blows past caller deadlines; instead, parse `Retry-After` and **fail immediately** if the requested delay exceeds your remaining `asyncio.timeout` SLA budget:

```python recipe tier=2 requires=3.12
from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx
import stamina

RETRYABLE_STATUS: frozenset[int] = frozenset({429, 502, 503, 504})


class RetryBudgetExceededError(RuntimeError):
    """Raised when an upstream Retry-After header exceeds the remaining SLA deadline."""


class RetryableStatusError(Exception):
    """Internal signal carrying a bounded server-requested backoff delay."""

    def __init__(self, status_code: int, retry_after_s: float | None) -> None:
        self.status_code = status_code
        self.retry_after_s = retry_after_s
        super().__init__(f"transient HTTP {status_code}")


def parse_retry_after_seconds(raw_header: str | None, *, now_utc: datetime) -> float | None:
    """Parse RFC 9110 Retry-After (delta-seconds or HTTP-date) into non-negative seconds."""
    if raw_header is None:
        return None
    stripped = raw_header.strip()
    if stripped.isdigit():
        return float(int(stripped))
    try:
        target = parsedate_to_datetime(stripped)
    except (TypeError, ValueError):
        return None
    aware = target if target.tzinfo is not None else target.replace(tzinfo=UTC)
    return max(0.0, (aware - now_utc).total_seconds())


async def post_idempotent_with_budget(
    client: httpx.AsyncClient,
    url: str,
    payload: dict[str, object],
    *,
    idempotency_key: str,
    total_budget_s: float = 10.0,
    attempt_timeout_s: float = 2.5,
) -> httpx.Response:
    """Retry transient POST failures safely with Idempotency-Key and SLA-capped Retry-After."""
    if not idempotency_key.strip():
        msg = "idempotency_key is mandatory before retrying HTTP POST"
        raise ValueError(msg)

    deadline = time.monotonic() + total_budget_s
    headers = {"Idempotency-Key": idempotency_key}

    async with asyncio.timeout(total_budget_s):
        async for attempt in stamina.retry_context(
            on=(httpx.TransportError, RetryableStatusError),
            attempts=4,
            timeout=total_budget_s,
            wait_initial=0.2,
            wait_max=3.0,
            wait_jitter=0.5,
        ):
            with attempt:
                resp = await client.post(
                    url,
                    json=payload,
                    headers=headers,
                    timeout=attempt_timeout_s,
                )
                if resp.status_code not in RETRYABLE_STATUS:
                    resp.raise_for_status()
                    return resp
                hint_s = parse_retry_after_seconds(
                    resp.headers.get("Retry-After"),
                    now_utc=datetime.now(UTC),
                )
                remaining = deadline - time.monotonic()
                if hint_s is not None and hint_s > remaining:
                    raise RetryBudgetExceededError(
                        f"Retry-After={hint_s:.1f}s exceeds remaining {remaining:.1f}s budget"
                    )
                if hint_s is not None and hint_s > 0.0:
                    await asyncio.sleep(hint_s)
                raise RetryableStatusError(resp.status_code, hint_s)
    msg = "unreachable: stamina raises on exhausted attempts"
    raise RuntimeError(msg)
```

## 3. `tenacity` Policy & PEP 695 Non-Mutating `fail_safe_async`

When using `tenacity`, combine `stop_after_attempt(N) | stop_after_delay(S)` with `wait_exponential_jitter(...)` and `reraise=True`. For optional read degradation, never pass `default=[]` or `default={}` at decoration time (which shares one mutable container across all failed calls!). Require a zero-arg `default_factory: Callable[[], T]` and catch narrow `Exception` tuples only:

```python recipe tier=2 requires=3.12
from __future__ import annotations

from collections.abc import Awaitable, Callable
from functools import wraps

from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    stop_after_delay,
    wait_exponential_jitter,
)


@retry(
    retry=retry_if_exception_type((ConnectionError, TimeoutError)),
    stop=stop_after_attempt(4) | stop_after_delay(12.0),
    wait=wait_exponential_jitter(initial=0.25, max=3.0, jitter=0.5),
    reraise=True,
)
async def call_transient_rpc[T](op: Callable[[], Awaitable[T]]) -> T:
    """Retry narrow transport errors with full exponential jitter."""
    return await op()


def fail_safe_async[**P, T](
    *,
    default_factory: Callable[[], T],
    catch: tuple[type[Exception], ...] = (ConnectionError, TimeoutError),
) -> Callable[[Callable[P, Awaitable[T]]], Callable[P, Awaitable[T]]]:
    """Degrade non-critical reads with a fresh per-failure value; never catches BaseException."""

    def _decorate(func: Callable[P, Awaitable[T]]) -> Callable[P, Awaitable[T]]:
        @wraps(func)
        async def _wrapped(*args: P.args, **kwargs: P.kwargs) -> T:
            try:
                return await func(*args, **kwargs)
            except catch:
                return default_factory()

        return _wrapped

    return _decorate
```

## 4. Pure Functional `CircuitBreaker` ADT + Single-Flight `HALF_OPEN` Probe

Mutable `@dataclass` circuit breakers (`self._failures += 1`) race under `TaskGroup` and `3.13t`/`3.14t` threads, and naive `HALF_OPEN` checks allow dozens of concurrent tasks to stampede a recovering service simultaneously.

Use the canonical two-layer split in `assets/circuit_breaker_adt.py`:

1. **Functional Core (`ClosedCircuit | OpenCircuit | HalfOpenCircuit`):**
   - `acquire_circuit_permit(state, policy, now_monotonic=...) -> tuple[CircuitState, PermitDecision]` transitions `OpenCircuit -> HalfOpenCircuit(probe_in_flight=True)` once `recovery_seconds` elapses, returning `ALLOW_PROBE` to **one** caller and `REJECT_PROBE_IN_FLIGHT` to concurrent callers until the probe resolves.
   - `record_circuit_outcome(state, policy, succeeded=..., now_monotonic=...) -> CircuitState` resets to `ClosedCircuit()` on success or re-opens `OpenCircuit(opened_at_monotonic=now_monotonic)` on probe/threshold failure.
2. **Imperative Shell (`AsyncCircuitBreakerGate`):**
   - Serializes pure state transitions under an `asyncio.Lock` (never holding the lock across `await operation()`), and releases `probe_in_flight=False` if the probe task itself is cancelled (`BaseException`) before upstream health is known!
   - Test state transitions deterministically in microseconds with an injected `MonotonicClockPort` or Hypothesis `RuleBasedStateMachine` (`py-testing`).
