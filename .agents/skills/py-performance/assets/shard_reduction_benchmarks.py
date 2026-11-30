"""Lock-free shard reduction, O(N) stream chunk accumulation, and free-threading probes."""

from __future__ import annotations

import functools
import sys
import time
import tracemalloc
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from rpds import HashTrieMap


@dataclass(frozen=True, slots=True, kw_only=True)
class StreamSummary:
    """56-byte-style slotted frozen summary for O(N) streamed chunk joins."""

    content: str
    chunk_count: int
    total_utf8_bytes: int
    ttfb_ms: float
    total_ms: float


def consume_text_stream(chunks: Iterable[str]) -> StreamSummary:
    """Accumulate text chunks in O(N) via list.append + ''.join without '+=' reallocation."""
    start = time.perf_counter()
    ttfb_ms = 0.0
    parts: list[str] = []
    byte_count = 0
    for idx, chunk in enumerate(chunks):
        if idx == 0:
            ttfb_ms = round((time.perf_counter() - start) * 1000.0, 3)
        parts.append(chunk)
        byte_count += len(chunk.encode("utf-8"))
    total_ms = round((time.perf_counter() - start) * 1000.0, 3)
    return StreamSummary(
        content="".join(parts),
        chunk_count=len(parts),
        total_utf8_bytes=byte_count,
        ttfb_ms=ttfb_ms,
        total_ms=total_ms,
    )


def is_free_threaded_runtime() -> bool:
    """Return True only when running on 3.13t/3.14t+ with the GIL actively disabled."""
    probe = getattr(sys, "_is_gil_enabled", None)
    return callable(probe) and not bool(probe())


@dataclass(frozen=True, slots=True, kw_only=True)
class ShardMetrics:
    """Immutable per-shard reduction record safe across 3.13t/3.14t threads without locks."""

    processed_items: int
    checksum_mod: int
    counts_by_tag: HashTrieMap[str, int]


def _reduce_single_shard(records: tuple[tuple[str, int], ...]) -> ShardMetrics:
    """Compute shard-local counts purely without touching shared mutable state."""
    local_counts: dict[str, int] = {}
    checksum = 0
    for tag, weight in records:
        local_counts[tag] = local_counts.get(tag, 0) + 1
        checksum = (checksum + weight * 31) % 1_000_000_007
    return ShardMetrics(
        processed_items=len(records),
        checksum_mod=checksum,
        counts_by_tag=HashTrieMap(local_counts),
    )


def merge_shard_metrics(left: ShardMetrics, right: ShardMetrics) -> ShardMetrics:
    """Associative pure merge of two immutable ShardMetrics values after thread join."""
    merged = left.counts_by_tag
    for tag, count in right.counts_by_tag.items():
        merged = merged.insert(tag, merged.get(tag, 0) + count)
    return ShardMetrics(
        processed_items=left.processed_items + right.processed_items,
        checksum_mod=(left.checksum_mod + right.checksum_mod) % 1_000_000_007,
        counts_by_tag=merged,
    )


def reduce_shards_parallel(
    shards: Sequence[tuple[tuple[str, int], ...]],
    *,
    max_workers: int = 4,
) -> ShardMetrics:
    """Map pure shard reducers across threads and merge after executor synchronization."""
    if isinstance(max_workers, bool) or max_workers < 1:
        msg = "max_workers must be an integer >= 1"
        raise ValueError(msg)
    empty = ShardMetrics(
        processed_items=0,
        checksum_mod=0,
        counts_by_tag=HashTrieMap(),
    )
    if not shards:
        return empty
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        # pool.map + tuple() forms the explicit synchronization boundary before reduction.
        partials = tuple(pool.map(_reduce_single_shard, shards))
    return functools.reduce(merge_shard_metrics, partials, empty)


def measure_top_allocations(
    workload: Callable[[], object],
    *,
    limit: int = 10,
) -> tuple[str, ...]:
    """Capture top line-level Python heap deltas via stdlib tracemalloc."""
    tracemalloc.start()
    try:
        before = tracemalloc.take_snapshot()
        _ = workload()
        after = tracemalloc.take_snapshot()
        deltas = after.compare_to(before, "lineno")
        return tuple(str(stat) for stat in deltas[:limit])
    finally:
        tracemalloc.stop()
