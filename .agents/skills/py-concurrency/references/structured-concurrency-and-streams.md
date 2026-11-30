# Structured Concurrency, Streams, `Runner`, and `3.14` Introspection

Deep-dive patterns for Python `3.13+` `asyncio.Queue.shutdown()`, `anyio` typed memory object streams, `asyncio.Runner` with `eager_task_factory`, `asyncio.to_thread` sync offloading, and Python `3.14` live `asyncio pstree` diagnostics.

## 1. Python `3.13+` `asyncio.Queue.shutdown()` (Replacing Sentinel Counting)

Manual sentinel counting (`for _ in range(workers): await queue.put(STOP)`) deadlocks if a consumer crashes while the bounded queue is full or when consumers scale dynamically. On Python `3.13+`, call `queue.shutdown()` once producers complete (waking all consumers with `asyncio.QueueShutDown` after draining) and `queue.shutdown(immediate=True)` on abort to unblock full `put()` waiters immediately:

```python recipe tier=1 requires=3.13
from __future__ import annotations

import asyncio
from collections.abc import Iterable


async def _produce_to_queue(items: Iterable[str], queue: asyncio.Queue[str]) -> None:
    try:
        for item in items:
            await queue.put(item)
    except BaseException:
        queue.shutdown(immediate=True)
        raise
    else:
        queue.shutdown()


async def _consume_from_queue(queue: asyncio.Queue[str]) -> tuple[str, ...]:
    shard_out: list[str] = []
    while True:
        try:
            raw = await queue.get()
        except asyncio.QueueShutDown:
            return tuple(shard_out)
        try:
            await asyncio.sleep(0)
            shard_out.append(raw.strip().upper())
        finally:
            queue.task_done()


async def run_bounded_pipeline(
    items: Iterable[str],
    *,
    worker_count: int = 4,
    queue_maxsize: int = 32,
) -> tuple[str, ...]:
    """Drain a bounded asyncio.Queue cleanly via Python 3.13+ Queue.shutdown()."""
    if isinstance(worker_count, bool) or worker_count < 1 or queue_maxsize < 1:
        msg = "worker_count and queue_maxsize must be integers >= 1"
        raise ValueError(msg)

    queue: asyncio.Queue[str] = asyncio.Queue(maxsize=queue_maxsize)
    async with asyncio.TaskGroup() as group:
        _ = group.create_task(_produce_to_queue(items, queue))
        worker_tasks = [group.create_task(_consume_from_queue(queue)) for _ in range(worker_count)]

    merged: list[str] = []
    for task in worker_tasks:
        merged.extend(task.result())
    return tuple(merged)
```

On Python `3.12` codebases that cannot yet require `3.13+`, prefer `anyio.create_memory_object_stream` (below) so `async with send_stream:` broadcasts `EndOfStream` deterministically without sentinel tokens.

## 2. `anyio` Task Groups, `CapacityLimiter`, and Typed Memory Streams

Unlike `asyncio.Queue()`, `anyio.create_memory_object_stream` defaults to `max_buffer_size=0`, which enforces **synchronous rendezvous backpressure** (every `send()` suspends until a receiver calls `receive()`). Only `math.inf` / `float("inf")` creates an unbounded stream (banned by `conc-require-bounded-queue`):

```python antipattern rule=conc-require-bounded-queue
import math
import anyio

bad_send, bad_recv = anyio.create_memory_object_stream(max_buffer_size=math.inf)
```

Clone `send_stream` or `receive_stream` with `.clone()` for MPMC fan-out and close every clone via `async with` so `receive_stream` terminates cleanly once the last sender exits:

```python recipe tier=2 requires=3.12
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import anyio
from anyio.streams.memory import MemoryObjectReceiveStream, MemoryObjectSendStream


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkItem:
    item_id: int
    payload: str


async def process_anyio_stream(
    items: Sequence[WorkItem],
    *,
    workers: int = 3,
    buffer_size: int = 16,
    deadline_seconds: float = 5.0,
) -> tuple[tuple[int, str], ...]:
    """Stream typed frozen records across bounded AnyIO workers with deterministic closure."""
    limiter = anyio.CapacityLimiter(workers)
    send_stream, recv_stream = anyio.create_memory_object_stream[WorkItem](
        max_buffer_size=buffer_size
    )
    out_send, out_recv = anyio.create_memory_object_stream[tuple[int, str]](
        max_buffer_size=len(items) + 1
    )

    async def _producer(tx: MemoryObjectSendStream[WorkItem]) -> None:
        async with tx:
            for item in items:
                await tx.send(item)

    async def _worker(
        rx: MemoryObjectReceiveStream[WorkItem],
        tx_out: MemoryObjectSendStream[tuple[int, str]],
    ) -> None:
        async with rx, tx_out:
            async for item in rx:
                async with limiter:
                    await anyio.sleep(0)
                    await tx_out.send((item.item_id, item.payload.upper()))

    with anyio.fail_after(deadline_seconds):
        async with anyio.create_task_group() as tg:
            tg.start_soon(_producer, send_stream)
            for _ in range(workers):
                tg.start_soon(_worker, recv_stream.clone(), out_send.clone())
            await recv_stream.aclose()
            await out_send.aclose()

    collected: list[tuple[int, str]] = []
    async with out_recv:
        async for pair in out_recv:
            collected.append(pair)
    return tuple(sorted(collected, key=lambda row: row[0]))
```

## 3. `asyncio.Runner`, `eager_task_factory` (`3.12+`), and `to_thread`

1. **`asyncio.Runner` (`3.11+`):** Prefer `with asyncio.Runner(loop_factory=...) as runner:` at CLI and worker entrypoints when multiple top-level `runner.run(...)` calls share one event loop and signal-handling lifecycle before final `runner.close()`.
2. **`asyncio.eager_task_factory` (`3.12+`):** Setting `loop.set_task_factory(asyncio.eager_task_factory)` executes a coroutine synchronously up to its first blocking `await`, avoiding `Task` scheduling overhead (`2x–5x` faster on cache-hit hot paths). **Ordering caveat:** Eager tasks run their prefix immediately during `create_task()` rather than on the next loop tick — never rely on deferred-start side-effect ordering!
3. **`asyncio.to_thread`:** Offload synchronous filesystem, `subprocess`, or legacy SDK calls via `await asyncio.to_thread(...)` (or a nested sync `def` helper) so the event loop never stalls:

```python antipattern rule=conc-no-blocking-call-in-async
async def stalled_handler() -> None:
    time.sleep(0.5)
```

```python recipe tier=1 requires=3.12
from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from pathlib import Path


def run_with_eager_tasks[T](main_coro: Coroutine[object, object, T]) -> T:
    """Execute an async entrypoint on a Runner configured with Python 3.12+ eager tasks."""
    def _make_loop() -> asyncio.AbstractEventLoop:
        loop = asyncio.new_event_loop()
        loop.set_task_factory(asyncio.eager_task_factory)
        return loop

    with asyncio.Runner(loop_factory=_make_loop) as runner:
        return runner.run(main_coro)


async def read_utf8_offloaded(path: Path) -> str:
    """Offload blocking disk read cleanly to the default thread executor."""
    return await asyncio.to_thread(path.read_text, encoding="utf-8")
```

## 4. Python `3.14+` Live Asyncio Task-Tree Introspection (`PEP 768`)

Python `3.14` ships zero-overhead external process inspection via `python -m asyncio ps <PID>` and `python -m asyncio pstree <PID>` — rendering live `TaskGroup` await chains and deadlocked coroutines without attaching `gdb` or adding debug endpoints:

```bash
# Flat table of active tasks and their current await stacks in process <PID>
python3.14 -m asyncio ps 48210

# Hierarchical TaskGroup await tree pinpointing exact stalled coroutines
python3.14 -m asyncio pstree 48210
```

Label live `pstree` commands as requiring **Python `3.14+`** (with host ptrace/same-UID permissions inside containers). For deterministic automated deadlock and cancellation testing via `asyncio.Event` and `asyncio.Barrier`, cite `py-testing`.
