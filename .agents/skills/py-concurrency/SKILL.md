---
name: py-concurrency
description: "Runs Python async concurrency, circuit breaker retries, backoff resilience, cached fallback, and context manager resource lifecycles. Use when writing TaskGroup, ExceptionGroup, asyncio timeout, aclosing, Queue shutdown, to_thread, pstree, anyio CapacityLimiter or create_memory_object_stream, BoundedSemaphore, stamina or tenacity wait_exponential_jitter retries for 502/504/429, fail_safe_async fallback without hiding cancellation, CircuitBreaker, __exit__ @contextmanager @asynccontextmanager Generator, UTF-8 file handles, ExitStack, or AsyncExitStack. Do not use for Result (py-errors), job queues (py-durable-jobs), or profiling (py-performance)."
license: Apache-2.0 AND MIT
compatibility: 'Requires Python 3.12+ (3.13+ for asyncio.Queue.shutdown; 3.14+ for python -m asyncio pstree). Optional: anyio>=4.4, stamina>=24.0, tenacity>=9.0, httpx>=0.27.'
metadata:
  owner: artagon
  version: "3.0.0"
---

# Python Structured Concurrency, Resilience & Resource Lifecycles

Skill marker: `artagon-python/py-concurrency/v3`.

Build leak-free in-process concurrency, fault-tolerant network boundaries, and deterministic resource scopes in Python `3.12`–`3.14+` using `asyncio.TaskGroup`, `anyio` memory streams, two-tier `asyncio.timeout()` budgets, `contextlib.aclosing()`, bounded retries with `Retry-After` caps, pure algebraic `CircuitBreaker` state, and `ExitStack` / `AsyncExitStack`.

## Reference & Asset Router

| Need | Resource |
| --- | --- |
| Python `3.13+` `asyncio.Queue.shutdown()`, `anyio` typed `MemoryObjectStream` (`0` rendezvous vs `math.inf`), `asyncio.Runner` + `eager_task_factory`, `asyncio.to_thread`, Python `3.14` `asyncio pstree` | [Structured Concurrency and Streams](references/structured-concurrency-and-streams.md) |
| `stamina` and `tenacity` jittered retries, HTTP `Retry-After` SLA caps, `Idempotency-Key` retry safety, PEP 695 `fail_safe_async`, pure algebraic `CircuitBreaker` + single-flight `HALF_OPEN` probe | [Resilience and Circuit Breakers](references/resilience-and-circuit-breakers.md) |
| `typing.Self` context protocols, `Generator[T, None, None]` / `AsyncGenerator[T, None]`, `BaseException` transaction rollback, canonical `ExitStack` & `AsyncExitStack` `pop_all()` mechanics | [Resource Lifecycles and ExitStack](references/resource-lifecycles-and-exitstack.md) |
| Dual-checker verified pure `CircuitBreaker` ADT, single-flight async gate, and `ManagedShardCluster` (`AsyncExitStack.pop_all()`) | [Canonical Concurrency & Resilience Module](assets/circuit_breaker_adt.py) |
| Standalone `ast-grep` rule pack (`6` `conc-*` rules) | [Per-Skill ast-grep Config](assets/ast-grep/sgconfig.yml) |

Sibling routing (plain-text citations only):

- `Ok[T] | Err[E]` railway algebra, `DomainError` hierarchies, and the `CancelledError` / `BaseException` golden rule: `py-errors`.
- Out-of-process durable workers, Transactional Outbox, and `IdempotencyKey` contracts: `py-durable-jobs`.
- CPU/memory profiling, construct footprints, `3.13t`/`3.14t` free-threading, and `InterpreterPoolExecutor`: `py-performance`.
- Composition Root `bootstrap.py` wiring `AppContext` over `AsyncExitStack`: `py-config` and `py-fastapi`.

## 1. Execution Model Selection

| Workload | Primary Primitive | Key Invariant |
| --- | --- | --- |
| Concurrent async HTTP / RPC / DB I/O (stdlib Tier 1) | `asyncio.TaskGroup` + `BoundedSemaphore` | Every child finishes or cancels before scope exit |
| Backend-agnostic async library (`asyncio` + `trio`, Tier 2) | `anyio.create_task_group` + `CapacityLimiter` | Zero orphan tasks; `0`-buffer stream = rendezvous |
| Blocking sync call inside `async def` | `await asyncio.to_thread(...)` | Never stall the event loop thread |
| CPU-bound multi-core work | Route to `py-performance` (`3.14t` / `InterpreterPoolExecutor`) | Asyncio coroutines run on one OS thread |

## 2. `TaskGroup`, `ExceptionGroup.split()`, and Non-Aborting `Result` Fan-Out

Never call `asyncio.gather()` or `asyncio.wait_for()`, and never discard `create_task()` handles:

```python antipattern rule=conc-no-gather-or-wait-for
async def legacy_fanout(urls: list[str]) -> list[object]:
    return await asyncio.gather(*(fetch_one(u) for u in urls), return_exceptions=True)
```

- **Fail-fast batch:** Spawn tasks on `asyncio.TaskGroup`; triage concurrent exceptions via PEP 654 `except*` or `ExceptionGroup.split()` / `.subgroup()`.
- **Partial-failure batch (replaces `return_exceptions=True`):** Catch expected `Exception` subclasses per item into a frozen `Result` (`py-errors`) so unexpected crashes and `asyncio.CancelledError` (`BaseException`) still cancel siblings immediately:

```python recipe tier=2 requires=3.12
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass


class TransientUpstreamError(Exception):
    """Expected per-item domain failure collected without aborting siblings."""


@dataclass(frozen=True, slots=True, kw_only=True)
class BatchOutcome[T]:
    succeeded: tuple[T, ...]
    failed_reasons: tuple[str, ...]


async def fanout_bounded_partial[K, V](
    keys: Sequence[K],
    fetch: Callable[[K], Awaitable[V]],
    *,
    max_in_flight: int = 8,
    budget_seconds: float = 5.0,
) -> BatchOutcome[V]:
    """Run bounded concurrent fetches while preserving expected per-item failures."""
    gate = asyncio.BoundedSemaphore(max_in_flight)

    async def _attempt(key: K) -> tuple[bool, V | None, str]:
        async with gate:
            try:
                return True, await fetch(key), ""
            except TransientUpstreamError as exc:
                return False, None, str(exc)

    async with asyncio.timeout(budget_seconds):
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(_attempt(key)) for key in keys]

    ok_items: list[V] = []
    errors: list[str] = []
    for task in tasks:
        is_ok, value, reason = task.result()
        if is_ok and value is not None:
            ok_items.append(value)
        elif not is_ok:
            errors.append(reason)
    return BatchOutcome(succeeded=tuple(ok_items), failed_reasons=tuple(errors))


def partition_upstream_errors(
    eg: ExceptionGroup[Exception],
) -> tuple[ExceptionGroup[Exception] | None, ExceptionGroup[Exception] | None]:
    """Split expected upstream errors from unexpected bugs via ExceptionGroup.split."""
    return eg.split(TransientUpstreamError)
```

## 3. Two-Tier Deadlines & `contextlib.aclosing()` Stream Hygiene

1. **Catch `TimeoutError` outside `async with asyncio.timeout(...)`:** Inside the block, Python raises `asyncio.CancelledError`, translating it to `TimeoutError` only in `__aexit__`. Pair a short per-attempt socket timeout with an outer total budget.
2. **Always wrap async generator loops in `contextlib.aclosing()`:** Breaking early from `async for` (via `break`, exception, or timeout cancellation) leaves an unwrapped async generator suspended at `yield` until GC, leaking open DB cursors or HTTP streams!

```python recipe tier=1 requires=3.12
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import aclosing


async def read_bounded_stream(
    source: AsyncIterator[bytes],
    *,
    max_chunks: int = 100,
    deadline_seconds: float = 3.0,
) -> tuple[bytes, ...]:
    """Close async generator deterministically on early exit or timeout."""
    collected: list[bytes] = []
    try:
        async with asyncio.timeout(deadline_seconds), aclosing(source) as safe_stream:
            async for chunk in safe_stream:
                collected.append(chunk)
                if len(collected) >= max_chunks:
                    break
    except TimeoutError:
        return tuple(collected)
    return tuple(collected)
```

## 4. Backpressure, Retries, Circuit Breakers & `ExitStack` Ownership

- **Queue vs AnyIO stream backpressure (`conc-require-bounded-queue`):**
  - `asyncio.Queue()` / `asyncio.Queue(maxsize=0)` is **unbounded** (forbidden; always pass `maxsize >= 1`).
  - `anyio.create_memory_object_stream()` defaults to `max_buffer_size=0`, which is **valid synchronous rendezvous backpressure**! Only `math.inf` / `float("inf")` makes an AnyIO stream unbounded (forbidden).
- **Single-layer jittered retries + `Retry-After` + `Idempotency-Key`:** Retry allowlisted transient transport/HTTP `{429, 502, 503, 504}` errors at **one** layer (`stamina` or `tenacity`), cap `Retry-After` sleeps against remaining outer `asyncio.timeout` budget, and require an `Idempotency-Key` (`py-durable-jobs`) before retrying `POST`/`PATCH` mutations (see [Resilience and Circuit Breakers](references/resilience-and-circuit-breakers.md)).
- **Pure algebraic `CircuitBreaker`:** Model `ClosedCircuit | OpenCircuit | HalfOpenCircuit` as frozen slotted ADTs transitioned purely, guarded at the shell by a single-flight `HALF_OPEN` probe lease ([Canonical Concurrency & Resilience Module](assets/circuit_breaker_adt.py)).
- **Sole owner of `ExitStack` / `AsyncExitStack`:** Acquire dynamic resource sets via `stack.enter_async_context(...)` and transfer ownership on the final line of `__aenter__` via `self._stack = stack.pop_all()` so partial-startup failures unwind in LIFO order ([Resource Lifecycles and ExitStack](references/resource-lifecycles-and-exitstack.md)).

## 5. Enforced `ast-grep` Rule Pack (`assets/ast-grep/`)

| Rule ID | Severity | Structural Defect Caught |
| --- | --- | --- |
| `conc-no-gather-or-wait-for` | `error` | Legacy `asyncio.gather(...)` and `asyncio.wait_for(...)` |
| `conc-no-unassigned-create-task` | `error` | Discarded statement-level `create_task(...)` handles |
| `conc-no-blocking-call-in-async` | `error` | Direct `time.sleep`, `requests.*`, `urlopen`, or `subprocess.*` inside `async def` |
| `conc-require-bounded-queue` | `error` | Unbounded `asyncio.Queue()`/`maxsize=0` and AnyIO `math.inf` streams (`0` rendezvous allowed) |
| `conc-require-network-timeout` | `error` | Top-level `requests.*`, `httpx.*`, or `urlopen(...)` missing `timeout=` |
| `conc-no-unmanaged-open` | `error` | `open()` / `Path.open()` outside `with ...:` or `ExitStack.enter_context(...)` |

## Harmless Invocation

Example: `py-concurrency audit src/my_pkg/shell/ for orphan tasks, unbounded queues, missing timeouts, and leaked handles`.

Run `ast-grep scan --config plugins/artagon-python/skills/py-concurrency/assets/ast-grep/sgconfig.yml` and inspect target modules read-only without modifying files. Report `mutations=none`.

## Output Contract

- Concurrency and lifecycle primitives selected (`TaskGroup`, `anyio` streams, `aclosing()`, `Queue.shutdown()`, `ExitStack`/`AsyncExitStack` `pop_all()`).
- Timeout, bulkhead, retry (`Retry-After` cap + `Idempotency-Key`), and pure `CircuitBreaker` guarantees verified.
- Verification status (`ast-grep`, `ruff`, `mypy --strict`, `basedpyright`, deterministic async/fake-clock tests, or `not checked`).
