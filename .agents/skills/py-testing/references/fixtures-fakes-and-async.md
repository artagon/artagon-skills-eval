# Fixtures, Structural Fakes, Port Contracts & Async Concurrency

## 1. Typed `Generator[T, None, None]` Fixtures & Isolation

Annotate every `yield` fixture with the 3-argument `Generator[T, None, None]` return type (Python `3.12` PEP 696 compatibility) and wrap `yield` in `try / finally` so teardown always runs when a test fails. Keep fixtures function-scoped whenever they hold mutable state (`test-no-mutable-shared-state-or-raw-environ`). Use `monkeypatch.setenv`/`delenv` instead of direct `os.environ` writes, and use `tmp_path` with explicit `encoding="utf-8"`.

```python recipe tier=2 requires=3.12
from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import pytest


@pytest.fixture
def workspace_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[Path, None, None]:
    target = tmp_path / "state.json"
    target.write_text('{"status": "ready"}\n', encoding="utf-8")
    monkeypatch.setenv("APP_STATE_FILE", str(target))
    try:
        yield target
    finally:
        if target.exists():
            target.unlink()
```

Use tuple argnames in `@pytest.mark.parametrize` (Ruff `PT006`) with explicit `pytest.param(..., id=...)` labels. Keep one behavior per test with zero `if/else` assertion branching inside test bodies. For Click `8.2+` Typer CLI tests (`CliRunner()` without removed `mix_stderr=`, setting `NO_COLOR=1`), route to `py-cli`.

Anti-pattern caught by `test-no-mutable-shared-state-or-raw-environ`:

```python antipattern rule=test-no-mutable-shared-state-or-raw-environ
@pytest.fixture(scope="session")
def shared_cache() -> dict[str, str]:
    return {}
```

## 2. Structural `Protocol` Fakes & Shared Port Contract Suites

Define fakes as plain classes that satisfy the Effect `Protocol` structurally (never subclassing the `Protocol`; see `py-functional-arch` for port design). Attach a static conformance witness (`_check: RepoPort = InMemoryRepo()`) so `mypy --strict` and `basedpyright strict` catch signature drift immediately.

Prove that every in-memory fake matches real adapter semantics (duplicate errors, missing keys, deterministic ordering, rollback on failure) by running one **Shared Port Contract Suite** parameterized across both the fake and the real adapter:

```python recipe tier=2 requires=3.12
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

import pytest


@dataclass(frozen=True, slots=True)
class Item:
    item_id: str
    title: str


class DuplicateItemError(Exception):
    pass


class ItemRepoPort(Protocol):
    def add(self, item: Item) -> None: ...
    def get(self, item_id: str) -> Item | None: ...
    def list_ids(self) -> tuple[str, ...]: ...


class InMemoryItemRepo:
    def __init__(self) -> None:
        self._rows: dict[str, Item] = {}

    def add(self, item: Item) -> None:
        if item.item_id in self._rows:
            raise DuplicateItemError(item.item_id)
        self._rows[item.item_id] = item

    def get(self, item_id: str) -> Item | None:
        return self._rows.get(item_id)

    def list_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._rows))


def _witness_item_repo() -> ItemRepoPort:
    return InMemoryItemRepo()


@pytest.fixture(params=("in_memory",), ids=("in_memory",))
def item_repo(request: pytest.FixtureRequest) -> ItemRepoPort:
    if request.param == "in_memory":
        return InMemoryItemRepo()
    raise ValueError(f"Unsupported adapter param: {request.param!r}")


def test_port_contract_add_get_and_duplicate_rejected(item_repo: ItemRepoPort) -> None:
    item = Item(item_id="i-01", title="alpha")
    item_repo.add(item)
    assert item_repo.get("i-01") == item
    assert item_repo.get("missing") is None
    with pytest.raises(DuplicateItemError, match="i-01"):
        item_repo.add(item)


def test_port_contract_deterministic_ordering(item_repo: ItemRepoPort) -> None:
    item_repo.add(Item(item_id="i-02", title="second"))
    item_repo.add(Item(item_id="i-01", title="first"))
    assert item_repo.list_ids() == ("i-01", "i-02")
```

Add the real persistence or filesystem adapter fixture as a second parameter (`params=("in_memory", "postgres")`) in integration suites so fake drift fails CI immediately.

### Deterministic Fault-Injection Fakes Over Mocks

Use queued scripted responses on a structural fake to test retries or timeouts without `AsyncMock`. When patching a third-party library boundary is genuinely unavoidable, enforce `spec_set=` or `autospec=True` and never patch private `_attributes`:

```python antipattern rule=test-no-unspecced-mock-or-private-patch
@patch.object(OrderService, "_validate_coupon", autospec=True)
def test_bad_private_patch(mock_fn: MagicMock) -> None:
    mock_fn.return_value = True
```

## 3. Deterministic Async Cancellation, Rendezvous & Backpressure

Never synchronize async tests with `time.sleep(...)` or unguarded `asyncio.sleep(0.5)` (`test-no-wall-clock-sleep`). Use `asyncio.Event` and `asyncio.Barrier` for exact state synchronization, `asyncio.TaskGroup` with `ExceptionGroup.subgroup(...)` for sibling failures, and `asyncio.timeout(...)` for bounded backpressure proofs:

```python recipe tier=2 requires=3.12
from __future__ import annotations

import asyncio

import pytest


async def test_mid_flight_cancellation_cleans_up_without_orphans() -> None:
    entered = asyncio.Event()
    cleaned_up = False

    async def worker() -> None:
        nonlocal cleaned_up
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleaned_up = True

    task = asyncio.create_task(worker())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cleaned_up is True
    assert task not in asyncio.all_tasks()


async def test_bounded_queue_enforces_backpressure() -> None:
    queue: asyncio.Queue[int] = asyncio.Queue(maxsize=1)
    await queue.put(1)
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.01):
            await queue.put(2)


async def test_barrier_proves_bounded_concurrency_high_water_mark() -> None:
    limiter = asyncio.Semaphore(2)
    barrier = asyncio.Barrier(2)
    in_flight = 0
    peak = 0

    async def slot() -> None:
        nonlocal in_flight, peak
        async with limiter:
            in_flight += 1
            peak = max(peak, in_flight)
            await barrier.wait()
            in_flight -= 1

    async with asyncio.TaskGroup() as group:
        group.create_task(slot())
        group.create_task(slot())
    assert peak == 2
```

When testing concurrent failures inside `asyncio.TaskGroup`, assert `with pytest.raises(ExceptionGroup) as exc_info:` and verify `exc_info.value.subgroup(ExpectedDomainError)` is non-None with the exact expected count of exceptions.

## 4. Free-Threaded Python (`3.13t` / `3.14t`) Contention Tests

Under free-threaded CPython (`python3.13t` / `python3.14t` with `-X gil=0` or `PYTHON_GIL=0`; see `py-performance`), test shared caches and frozen ADTs under simultaneous multi-thread contention using `ThreadPoolExecutor` + `threading.Barrier`:

```python recipe tier=2 requires=3.12
from __future__ import annotations

import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PolicySnapshot:
    version: int
    limit: int


def is_gil_disabled() -> bool:
    check = getattr(sys, "_is_gil_enabled", None)
    return callable(check) and check() is False


def test_frozen_snapshot_reads_are_race_free_under_barrier() -> None:
    snapshot = PolicySnapshot(version=3, limit=100)
    parties = 8
    barrier = threading.Barrier(parties)

    def reader(worker_id: int) -> tuple[int, int]:
        barrier.wait()
        total = sum(snapshot.limit for _ in range(200))
        return worker_id, total

    with ThreadPoolExecutor(max_workers=parties) as pool:
        results = list(pool.map(reader, range(parties)))
    assert all(total == 20_000 for _, total in results)
```

In a dedicated `3.14t` CI lane (`PYTHON_GIL=0`), add a direct assertion `assert is_gil_disabled() is True` so a misconfigured GIL-enabled interpreter fails closed instead of silently running a GIL-masked test.
