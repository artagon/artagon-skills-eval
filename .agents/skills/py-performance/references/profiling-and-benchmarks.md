# Profiling Workflows, Streaming I/O & Vectorization Reference

Measure-first workflows for `scalene`, `memray`, `py-spy`, `tracemalloc`, `-X importtime`, `-X perf`, PEP 669 `sys.monitoring`, `O(N)` streaming chunk joins, and columnar vectorization.

## 1. CLI Profilers: `scalene`, `memray`, `py-spy`, and `-X perf`

```bash
# 1. Cold-start import profile (inspect with rank_importtime_log below)
python3 -B -X importtime -m my_pkg --help 2> importtime.log

# 2. Scalene: Python vs native C/Rust CPU % + per-line memory & copy volume
uvx scalene --cli --cpu --memory -m my_pkg.bench

# 3. Memray: native C/Rust/PyArrow + Python heap flamegraph
uvx memray run -o heap.bin -m my_pkg.bench
uvx memray flamegraph heap.bin

# 4. py-spy: low-overhead sampling SVG flamegraph including native frames
uvx py-spy record --native -o cpu.svg -- python3 -B -m my_pkg.bench

# 5. Linux perf jitdump / frame map support (Python 3.12+)
python3 -B -X perf -m my_pkg.bench
```

Parse `-X importtime` logs cleanly via a typed helper module (avoiding multi-line `python -c` shell one-liners):

```python recipe tier=1 requires=3.12
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True, kw_only=True)
class ImportTimingRow:
    cumulative_ms: float
    self_ms: float
    module_name: str


def rank_importtime_log(log_path: Path, *, limit: int = 15) -> tuple[ImportTimingRow, ...]:
    """Return top cumulative import hotspots from a 'python -X importtime' stderr log."""
    rows: list[ImportTimingRow] = []
    with log_path.open("r", encoding="utf-8") as handle:
        for line in handle:
            if not line.startswith("import time:") or "|" not in line or "self [us]" in line:
                continue
            cols = [col.strip() for col in line.split(":", 1)[1].split("|")]
            if len(cols) == 3 and cols[0].isdigit() and cols[1].isdigit():
                rows.append(
                    ImportTimingRow(
                        cumulative_ms=round(int(cols[1]) / 1000.0, 2),
                        self_ms=round(int(cols[0]) / 1000.0, 2),
                        module_name=cols[2],
                    )
                )
    ranked = sorted(rows, key=lambda r: (r.cumulative_ms, r.self_ms), reverse=True)
    return tuple(ranked[:limit])
```

## 2. PEP 669 `sys.monitoring` (`3.12+`) & `tracemalloc` Heap Deltas

Python `3.12+` PEP 669 (`sys.monitoring`) replaces high-overhead `sys.settrace` hooks with zero-cost-when-inactive VM instrumentation for targeted call/exception counting. Pair it with `measure_top_allocations` (`assets/shard_reduction_benchmarks.py`) for stdlib-only diagnostics:

```python recipe tier=1 requires=3.12
from __future__ import annotations

import sys
from collections.abc import Callable
from types import CodeType


def count_python_calls[T](workload: Callable[[], T]) -> tuple[T, int]:
    """Count Python CALL events during workload using low-overhead PEP 669 sys.monitoring."""
    tool_id = sys.monitoring.PROFILER_ID
    calls = 0

    def _on_call(_code: CodeType, _offset: int, _callable: object, _arg0: object) -> None:
        nonlocal calls
        calls += 1

    sys.monitoring.use_tool_id(tool_id, "artagon-call-counter")
    try:
        sys.monitoring.register_callback(tool_id, sys.monitoring.events.CALL, _on_call)
        sys.monitoring.set_events(tool_id, sys.monitoring.events.CALL)
        result = workload()
        return result, calls
    finally:
        sys.monitoring.set_events(tool_id, sys.monitoring.events.NO_EVENTS)
        sys.monitoring.register_callback(tool_id, sys.monitoring.events.CALL, None)
        sys.monitoring.free_tool_id(tool_id)
```

For caches keyed by ephemeral objects, prefer `weakref.WeakValueDictionary` or bounded `@functools.lru_cache(maxsize=1024)` (never unbounded `maxsize=None` on untrusted keys). Note that under `3.13t`/`3.14t` free-threading, a single hot `@lru_cache` adds internal lock contention across threads — prefer precomputed immutable `rpds.HashTrieMap` tables on read-mostly hot paths.

## 3. Streaming Line Iteration & `O(N)` Chunk Accumulation

Never materialize whole files into lists before looping (`perf-no-readlines-in-loop`), and never concatenate strings or bytes with `+=` inside loops (`perf-no-quadratic-str-concat-in-loop`):

```python antipattern rule=perf-no-readlines-in-loop
for raw_line in log_path.read_text(encoding="utf-8").splitlines():
    parse_record(raw_line)
```

```python antipattern rule=perf-no-quadratic-str-concat-in-loop
def concat_bad(chunks: list[str]) -> str:
    acc = ""
    for item in chunks:
        acc += item
    return acc
```

Instead:
- Iterate directly over `with path.open("r", encoding="utf-8") as fh: for line in fh:` for `O(1)` resident line buffers.
- Accumulate streamed network/LLM/archive chunks in `list[str]` + `"".join(parts)` and return a frozen slotted `StreamSummary` (`consume_text_stream` in `assets/shard_reduction_benchmarks.py`).
- Convert repeated `x in allowed_list` membership checks inside loops into a prebuilt `frozenset` (`O(1)`).

## 4. `rpds.HashTrieMap`, Vectorization (`Polars` / `PyArrow` / `NumPy`), and `pytest-benchmark`

1. **Persistent functional updates (`rpds.HashTrieMap`):** Evolving a 2,000-key immutable state dictionary 200 times via `HashTrieMap.insert(k, v)` runs `1,754x` faster than copying `MappingProxyType`.
2. **Columnar & numerical vectorization:** Move multi-megabyte CSV/JSONL/Parquet scans and numerical kernels out of Python `for` loops into `polars` lazy query plans (`pl.scan_parquet(...).filter(...).select(...).collect()`), `pyarrow` record batches, or `numpy` ufuncs:

```python recipe tier=2 requires=3.12
from __future__ import annotations

from pathlib import Path

import polars as pl


def summarize_latency_parquet(parquet_glob: Path) -> list[dict[str, object]]:
    """Push predicate filtering and aggregation into Polars Rust execution engine."""
    frame = (
        pl.scan_parquet(str(parquet_glob))
        .filter(pl.col("status_code") >= 500)
        .group_by("route")
        .agg(
            pl.len().alias("error_count"),
            pl.col("duration_ms").quantile(0.99).alias("p99_ms"),
        )
        .sort("error_count", descending=True)
        .collect()
    )
    return frame.to_dicts()
```

3. **Regression benchmarks (`pytest-benchmark`):** Gate hot parsers and reducers with `@pytest.mark.benchmark` fixtures (`py-testing`) comparing `TypeAdapter.validate_json(raw_bytes)` and slotted `@dataclass` construction baselines across commits.
