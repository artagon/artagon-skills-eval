# Deterministic Resource Lifecycles & Canonical `ExitStack` / `AsyncExitStack`

`py-concurrency` is the **sole canonical owner** of `contextlib.ExitStack` and `contextlib.AsyncExitStack` lifecycle mechanics, `stack.pop_all()` partial-initialization rollback, `typing.Self` context protocols, and `Generator[T, None, None]` / `AsyncGenerator[T, None]` context-manager annotations.

## 1. Class-Based Sync & Async Context Managers (`typing.Self` & `-> None`)

1. **Return `typing.Self` from `__enter__` / `__aenter__`:** Preserves exact subclass types without string forward references.
2. **Annotate `__exit__` / `__aexit__` as `-> None` (never `-> bool`)** unless intentionally swallowing an exception. Annotating `-> bool` forces `mypy --strict` and `basedpyright` to assume exceptions inside `with` may be suppressed, disabling post-`with` type narrowing and reachability checks!
3. **Mandate `encoding="utf-8"` and `with` / `ExitStack` management (`conc-no-unmanaged-open`):**

```python antipattern rule=conc-no-unmanaged-open
raw_config = Path("service.toml").open("r", encoding="utf-8").read()
```

```python recipe tier=1 requires=3.12
from __future__ import annotations

from pathlib import Path
from types import TracebackType
from typing import IO, Self, final


@final
class ManagedUtf8Reader:
    """Deterministic UTF-8 line reader releasing its OS file descriptor on exit."""

    __slots__ = ("_handle", "_path")

    def __init__(self, path: Path) -> None:
        self._path = path
        self._handle: IO[str] | None = None

    def __enter__(self) -> Self:
        self._handle = self._path.open("r", encoding="utf-8")
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        del exc_type, exc_val, exc_tb
        if self._handle is not None:
            handle = self._handle
            self._handle = None
            handle.close()

    def non_empty_lines(self) -> tuple[str, ...]:
        if self._handle is None:
            msg = "ManagedUtf8Reader must be entered via a 'with' block"
            raise RuntimeError(msg)
        return tuple(line.rstrip("\n") for line in self._handle if line.strip())
```

## 2. `@contextmanager` Typing (`Generator[T, None, None]`) & `BaseException` Rollback

- **Python `3.12` vs `3.13+` arity compatibility:** PEP 696 `TypeVar` defaults (`Generator[T]`) landed in Python `3.13`; on `3.12`, `typing.Generator[T]` raises `TypeError` at runtime under `get_type_hints()`, while `@contextmanager -> Iterator[T]` triggers `basedpyright` `reportDeprecated`. Always write **`Generator[T, None, None]`** and **`AsyncGenerator[T, None]`** from `collections.abc`.
- **Never use mutable `list` out-parameters** (`yield holder: list[float]`): return frozen measurement tuples from pure wrappers or yield an explicit read-only protocol handle.
- **Catch `BaseException` before `ROLLBACK` + unconditional `raise`:** Because `asyncio.CancelledError` inherits from `BaseException` (`py-errors`), `except Exception:` skips transaction rollback on task cancellation!

```python recipe tier=1 requires=3.12
from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncGenerator, Generator
from contextlib import asynccontextmanager, contextmanager
from typing import Protocol


class AsyncTxPort(Protocol):
    async def execute(self, sql: str) -> None: ...


class StopwatchView(Protocol):
    def elapsed_ms(self) -> float: ...


class _MonotonicStopwatch:
    __slots__ = ("_end", "_start")

    def __init__(self, start: float) -> None:
        self._start = start
        self._end: float | None = None

    def freeze(self, end: float) -> None:
        self._end = end

    def elapsed_ms(self) -> float:
        end = self._end if self._end is not None else time.perf_counter()
        return round((end - self._start) * 1000.0, 3)


@contextmanager
def measure_scope() -> Generator[StopwatchView, None, None]:
    """Yield a read-only stopwatch view without mutable list out-parameters."""
    watch = _MonotonicStopwatch(time.perf_counter())
    try:
        yield watch
    finally:
        watch.freeze(time.perf_counter())


@asynccontextmanager
async def transactional_scope(conn: AsyncTxPort) -> AsyncGenerator[AsyncTxPort, None]:
    """Roll back cleanly on both Exception and CancelledError, shielding ROLLBACK."""
    await conn.execute("BEGIN")
    try:
        yield conn
        await conn.execute("COMMIT")
    except BaseException:
        await asyncio.shield(conn.execute("ROLLBACK"))
        raise
```

## 3. Canonical `ExitStack` & `AsyncExitStack` (`stack.pop_all()`)

Use `ExitStack` and `AsyncExitStack` whenever acquiring:
1. **Dynamic `N`-resource collections** (opening `N` files or `N` shard sessions where failure on resource `K` must unwind `0..K-1` in LIFO order).
2. **Conditional contexts** (entering an optional lock, trace span, or temp directory only when a flag is set).
3. **Multi-resource startup (`stack.pop_all()`):** Inside `__aenter__` or a service lifespan factory (`py-config` `bootstrap.py`, `py-fastapi` `lifespan`), open every dependency on a temporary `AsyncExitStack` and call `pop_all()` **only on the final line**. If resource #3 raises during startup, `temp_stack` automatically closes #2 and #1; once `pop_all()` succeeds, ownership transfers to the caller's teardown!

Always pair `AsyncExitStack` shard acquisition with `asyncio.TaskGroup` concurrent execution (never serial `[await c.fetch() for c in conns]` list comprehensions):

```python recipe tier=2 requires=3.12
from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager, AsyncExitStack, ExitStack
from pathlib import Path
from typing import Protocol


class ShardClientPort(Protocol):
    async def fetch_health(self) -> str: ...


def read_utf8_bundle(paths: Sequence[Path]) -> tuple[str, ...]:
    """Open N UTF-8 files atomically; unwind opened handles in LIFO order on failure."""
    with ExitStack() as stack:
        handles = [stack.enter_context(path.open("r", encoding="utf-8")) for path in paths]
        return tuple(handle.read() for handle in handles)


async def probe_shards_concurrently(
    hosts: Sequence[str],
    connect: Callable[[str], AbstractAsyncContextManager[ShardClientPort]],
    *,
    budget_seconds: float = 4.0,
) -> tuple[str, ...]:
    """Acquire dynamic shard sessions via AsyncExitStack and query concurrently via TaskGroup."""
    async with asyncio.timeout(budget_seconds), AsyncExitStack() as stack:
        clients = [await stack.enter_async_context(connect(host)) for host in hosts]
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(client.fetch_health()) for client in clients]
        return tuple(task.result() for task in tasks)
```

See `ManagedShardCluster` in `assets/circuit_breaker_adt.py` for the full dual-checker verified `temp_stack.pop_all()` class lifecycle.
