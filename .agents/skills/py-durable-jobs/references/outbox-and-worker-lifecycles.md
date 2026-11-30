# Transactional Outbox, Async Brokers, Temporal & `SIGTERM` Worker Lifecycles

Detailed implementation patterns for SQL Transactional Outbox relays, `Taskiq`/`ARQ` async workers, `Temporal` deterministic workflow boundaries, two-phase `SIGTERM` worker draining, and hardened Celery `SoftTimeLimitExceeded` (`Exception`) ordering.

## 1. SQL Transactional Outbox Relay (`INSERT` + `FOR UPDATE SKIP LOCKED`)

`py-durable-jobs` is the **sole owner** of the Transactional Outbox pattern (citing `py-persistence` for SQL `SET LOCAL lock_timeout` and `FOR UPDATE SKIP LOCKED` locking semantics).

1. **Enqueue atomically inside the business transaction:** Write domain changes and `INSERT INTO outbox_messages (message_id, idempotency_key, topic, payload_json, status, created_at)` on the **same** database unit of work.
2. **Claim and relay batches without cross-worker contention:** Each relay loop claims up to `batch_size` pending rows with `FOR UPDATE SKIP LOCKED`, publishes over the broker port with `idempotency_key`, and marks rows `dispatched` (or increments `attempts` / routes to `dead_lettered`):

```python recipe tier=2 requires=3.12
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

CLAIM_OUTBOX_BATCH_SQL = """
SELECT message_id, idempotency_key, topic, payload_json, attempts
FROM outbox_messages
WHERE status = 'pending'
ORDER BY created_at ASC
LIMIT :batch_size
FOR UPDATE SKIP LOCKED
"""


@dataclass(frozen=True, slots=True, kw_only=True)
class ClaimedOutboxRow:
    message_id: UUID
    idempotency_key: str
    topic: str
    payload_json: bytes
    attempts: int


class OutboxStorePort(Protocol):
    async def claim_pending_batch(self, *, batch_size: int) -> Sequence[ClaimedOutboxRow]: ...
    async def mark_dispatched(self, message_ids: Sequence[UUID]) -> None: ...
    async def mark_retry_or_dlq(
        self, message_id: UUID, *, attempts: int, max_attempts: int
    ) -> None: ...


class BrokerPublishPort(Protocol):
    async def publish(
        self, *, topic: str, payload_json: bytes, idempotency_key: str
    ) -> None: ...


async def relay_outbox_batch(
    store: OutboxStorePort,
    broker: BrokerPublishPort,
    *,
    batch_size: int = 50,
    max_attempts: int = 5,
) -> int:
    """Publish one locked outbox batch idempotently and record terminal states."""
    claimed = await store.claim_pending_batch(batch_size=batch_size)
    if not claimed:
        return 0
    dispatched_ids: list[UUID] = []
    for row in claimed:
        try:
            await broker.publish(
                topic=row.topic,
                payload_json=row.payload_json,
                idempotency_key=row.idempotency_key,
            )
        except (ConnectionError, TimeoutError):
            await store.mark_retry_or_dlq(
                row.message_id,
                attempts=row.attempts + 1,
                max_attempts=max_attempts,
            )
        else:
            dispatched_ids.append(row.message_id)
    if dispatched_ids:
        await store.mark_dispatched(tuple(dispatched_ids))
    return len(dispatched_ids)
```

## 2. Async-Native Brokers (`Taskiq` / `ARQ`) vs Durable `Temporal` Workflows

1. **`Taskiq` / `ARQ` / `SAQ` (Stateless Async Jobs):**
   - Share pooled `httpx.AsyncClient` and SQLAlchemy `async_sessionmaker` via worker startup/shutdown lifespan hooks (`AsyncExitStack` in `py-concurrency` — never instantiate pools per message!).
   - Extract `traceparent` from `WorkerCommand` to link worker spans as children of the originating HTTP/CLI trace (`py-observability`).
2. **`Temporal` (`temporalio` — Multi-Step Sagas):**
   - **Workflow code must be 100% deterministic:** Never perform network I/O, disk reads, `datetime.now()`, `uuid4()`, or `random` directly inside `@workflow.defn` (use `workflow.now()`, `workflow.uuid4()`, and frozen Pydantic DTO inputs/outputs).
   - **Isolate all side effects in `@activity.defn`:** Set explicit `start_to_close_timeout` and `RetryPolicy(maximum_attempts=..., non_retryable_error_types=[...])` on every `workflow.execute_activity(...)` call, passing deterministic idempotency keys into external providers.

## 3. Deterministic Two-Phase `SIGTERM` Worker Drain

Container orchestrators send `SIGTERM` and wait `terminationGracePeriodSeconds` before `SIGKILL`. Drain workers in two explicit phases (`py-concurrency`):

1. **Phase 1 (Stop intake):** `SIGTERM` sets `stop_intake.set()` so the poll loop stops fetching new broker messages immediately.
2. **Phase 2 (Bounded in-flight drain):** Exit the `asyncio.TaskGroup` inside `asyncio.timeout(drain_timeout_s)` so active handlers commit or checkpoint cleanly before `AsyncExitStack` closes DB/HTTP pools:

```python recipe tier=2 requires=3.12
from __future__ import annotations

import asyncio
import signal
from collections.abc import Awaitable, Callable
from typing import Protocol


class MessageConsumerPort(Protocol):
    async def poll_next(self, *, timeout_s: float) -> bytes | None: ...
    async def ack(self, payload: bytes) -> None: ...


async def run_graceful_worker(
    consumer: MessageConsumerPort,
    handle_message: Callable[[bytes], Awaitable[None]],
    *,
    max_concurrency: int = 8,
    drain_timeout_s: float = 25.0,
) -> None:
    """Stop polling on SIGTERM and drain in-flight tasks within drain_timeout_s."""
    stop_intake = asyncio.Event()
    gate = asyncio.BoundedSemaphore(max_concurrency)
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop_intake.set)

    async def _run_one(raw: bytes) -> None:
        try:
            await handle_message(raw)
            await consumer.ack(raw)
        finally:
            gate.release()

    try:
        async with asyncio.TaskGroup() as group:
            while not stop_intake.is_set():
                await gate.acquire()
                raw = await consumer.poll_next(timeout_s=1.0)
                if raw is None:
                    gate.release()
                    continue
                _ = group.create_task(_run_one(raw))
            # Phase 2: stop_intake is set; bound remaining in-flight tasks.
            async with asyncio.timeout(drain_timeout_s):
                pass
    finally:
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.remove_signal_handler(sig)
```

## 4. Hardened Celery Configuration & `SoftTimeLimitExceeded` (`Exception`) Trap

Never leave Celery retry policies unbounded (`jobs-no-unbounded-retry-policy`):

```python antipattern rule=jobs-no-unbounded-retry-policy
@celery_app.task(bind=True, max_retries=None)
def unbounded_worker(self: Task, raw_json: str) -> None:
    pass
```

When operating Celery workers:
- Configure `task_serializer="json"`, `result_serializer="json"`, `accept_content=["json"]`, `enable_utc=True`, `timezone="UTC"`, `task_acks_late=True`, `task_reject_on_worker_lost=True`, `worker_prefetch_multiplier=1`, `task_soft_time_limit=240`, and `task_time_limit=300`.
- **Order `except SoftTimeLimitExceeded:` BEFORE any generic `except Exception:`!** In `billiard` / `celery`, `SoftTimeLimitExceeded` subclasses **`Exception`** (`issubclass(SoftTimeLimitExceeded, Exception) is True`), NOT `BaseException`. Catching `Exception` broadly to build an `Err(...)` or trigger `self.retry(...)` traps `SoftTimeLimitExceeded` until `task_time_limit` kills the worker process via `SIGKILL` (`WorkerLostError`)!

```python recipe tier=2 requires=3.12
from __future__ import annotations

from celery import Celery
from celery.exceptions import SoftTimeLimitExceeded


class TransientGatewayError(Exception):
    """Allowlisted retryable upstream failure."""


def configure_json_celery(broker_url: str) -> Celery:
    """Create a JSON-only, late-ack Celery application without import-time globals."""
    app = Celery("durable_worker", broker=broker_url)
    app.conf.update(
        task_serializer="json",
        result_serializer="json",
        accept_content=["json"],
        timezone="UTC",
        enable_utc=True,
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        worker_prefetch_multiplier=1,
        task_soft_time_limit=240,
        task_time_limit=300,
    )
    return app


def run_celery_step_safely(
    execute_step: object,
    flush_partial_state: object,
) -> str:
    """Demonstrate mandatory SoftTimeLimitExceeded (Exception) catch ordering."""
    if not callable(execute_step) or not callable(flush_partial_state):
        msg = "callbacks must be callable"
        raise TypeError(msg)
    try:
        execute_step()
    except SoftTimeLimitExceeded:
        # Must precede generic Exception handlers because SoftTimeLimitExceeded is an Exception!
        flush_partial_state()
        raise
    except TransientGatewayError:
        raise
    except Exception as exc:
        return f"permanent_failure:{type(exc).__name__}"
    return "succeeded"
```
