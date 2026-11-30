---
name: py-performance
description: "Profiles slow Python CPU hot loops, memory leaks, CLI startup imports, zstd streaming, and multi-core scaling. Use when running scalene, memray, py-spy flamegraphs, cProfile, tracemalloc, -X importtime, sys.monitoring, or pytest-benchmark, tuning slots footprints, TypeAdapter, MappingProxyType vs rpds HashTrieMap, StreamSummary chunking, Polars, PyArrow, compression.zstd, InterpreterPoolExecutor, or 3.14t _is_gil_enabled. Do not use for Pydantic ADTs (py-pydantic-adts) or TaskGroup (py-concurrency)."
license: Apache-2.0 AND MIT
compatibility: 'Requires Python 3.12+ (3.13t/3.14t for free-threading; 3.14+ for compression.zstd and concurrent.futures.InterpreterPoolExecutor). Optional: scalene, memray, py-spy, rpds-py, polars.'
metadata:
  owner: artagon
  version: "3.0.0"
---

# Python Profiling, Memory Layout & Multi-Core Scaling

Skill marker: `artagon-python/py-performance/v3`.

Measure before optimizing: localize CPU, native C/Rust extension, heap, and CLI startup bottlenecks with `scalene`, `memray`, `py-spy`, `tracemalloc`, `-X importtime`, and PEP 669 `sys.monitoring`; choose data layouts from canonical latency/footprint tables; stream compressed data with Python `3.14+` `compression.zstd`; and scale CPU-bound workloads across cores via **free-threaded Python `3.13t`/`3.14t`** lock-free shard reduction or Python `3.14+` **`concurrent.futures.InterpreterPoolExecutor`**.

## Reference & Asset Router

| Need | Resource |
| --- | --- |
| `scalene`, `memray`, `py-spy`, `tracemalloc`, `-X perf`, PEP 669 `sys.monitoring`, `-X importtime` parser, `O(N)` `StreamSummary` chunk joins, Polars/PyArrow/NumPy vectorization, `pytest-benchmark` | [Profiling, Streaming & Vectorization](references/profiling-and-benchmarks.md) |
| Free-threaded `3.13t`/`3.14t` lock-free shard reduction (`-X gil=0`, post-import `sys._is_gil_enabled()`, `Py_MOD_GIL_NOT_USED`), Python `3.14+` `compression.zstd` (`PEP 784`), Python `3.14+` `concurrent.futures.InterpreterPoolExecutor` (`PEP 734`) | [Free-Threading, Zstd & Subinterpreters](references/free-threading-zstd-subinterpreters.md) |
| Dual-checker verified `StreamSummary`, `ShardMetrics`, lock-free `reduce_shards_parallel`, `is_free_threaded_runtime`, and `measure_top_allocations` | [Canonical Shard Reduction & Benchmarks Module](assets/shard_reduction_benchmarks.py) |
| Standalone `ast-grep` rule pack (`3` `perf-*` rules) | [Per-Skill ast-grep Config](assets/ast-grep/sgconfig.yml) |

Sibling routing (plain-text citations only):

- Frozen Pydantic v2 ADT schema design (`FrozenModel`, `PersistentMap`, `PersistentSet`): `py-pydantic-adts`.
- Async I/O `TaskGroup`, `anyio`, `BoundedSemaphore`, and `AsyncExitStack` lifecycles: `py-concurrency`.
- Typer `LazyTyperGroup` and `<50 ms` Tier-0 CLI shim architecture: `py-cli`.
- SQLAlchemy 2.0 N+1 query elimination and PostgreSQL index/`EXPLAIN` tuning: `py-persistence`.

## 1. Measure-First Profiler Selection

| Bottleneck Question | Tool & Command | Key Advantage |
| --- | --- | --- |
| Python vs C/Rust CPU + line memory copy | `uvx scalene --cli --cpu --memory script.py` | Splits Python vs native (`pydantic-core`, `polars`) time |
| Native C/Rust/PyArrow + Python heap leaks | `uvx memray run -o out.bin -m my_pkg && uvx memray flamegraph out.bin` | Tracks native allocations invisible to `tracemalloc` |
| Live production sampling flamegraph | `uvx py-spy record --native -o fg.svg --pid <PID>` | Attach-by-PID with minimal overhead; Linux `python3 -X perf` |
| CLI `--help` / cold-start import chain | `python3 -X importtime -m my_pkg --help 2> importtime.log` | Exact self/cumulative microsecond import tree |
| Low-overhead in-process call/line counters | `sys.monitoring` (`3.12+`, PEP 669) / `tracemalloc` | Near-zero overhead when events are disabled; zero deps |

## 2. Canonical CLI `-X importtime` & Construct Footprint Tables (Sole Owner)

`py-performance` is the **sole canonical owner** of both verified benchmark tables below (measured on Python `3.13.13`, Click `8.5.1`, Typer `0.29.3`, Pydantic `2.14.4`).

### CLI Cold-Start Import Baselines (`--help` Budget: `<100 ms` Typer, `<50 ms` Shim)

| Top-Level Import Stack | Cold Start (`--help`) | Architectural Action |
| --- | ---: | --- |
| Bare `python3 -I -S -B` | `39.4 ms` | Tier-0 hook/wire shim baseline (`<50 ms`) |
| Stdlib `argparse` | `47.1 ms` | Tier-0 zero-dep CLI (`py-cli`) |
| `typer` alone | `82.5 ms` | Meets `<100 ms` root `--help` / `--version` budget |
| `typer` + `rich` + `pydantic` eager | `116.0 ms` | Defer `rich`/`pydantic` inside command bodies or `LazyTyperGroup` (`py-cli`) |
| `+ pydantic-settings` eager | `204.9 ms` | Never import/instantiate settings at CLI module import time (`py-config`) |

### 50,000-Construction Latency & Instance Footprint Matrix

| Construct | Median Latency | Instance Footprint | Optimal Workload |
| --- | ---: | ---: | --- |
| `TypedDict` (`ReadOnly` on `3.13+`) | `0.12 us/op` | `184 B` | Zero-copy JSON-shaped internal dicts |
| `NamedTuple` | `0.21 us/op` | `64 B` | Compact positional coordinates / numeric tuples |
| `@dataclass(frozen=True, slots=True, kw_only=True)` | `0.42 us/op` | `56 B` | Hot internal records, envelopes, builders, `AppContext` |
| `@dataclass(frozen=True)` (missing `slots=True`) | `0.42 us/op` | `144 B` | Avoid — wastes `88 B` per `__dict__` allocation |
| `BaseModel(frozen=True, extra="forbid")` | `0.92 us/op` | `256 B` | Untrusted JSON/env/wire parse boundaries (`py-pydantic-adts`) |
| `BaseModel.model_construct(...)` | `1.36 us/op` | `256 B` | **Avoid** — slower than Rust `__init__` on small models and bypasses invariants |

## 3. Hot-Path Data, `TypeAdapter`, and Streaming Rules

1. **Hoist `TypeAdapter` to module `Final` (`perf-no-function-scoped-typeadapter`):** Rebuilding `TypeAdapter` inside a function recompiles the `pydantic-core` Rust schema on every call (`50x–100x` slower); parse raw wire bytes in one pass via `ADAPTER.validate_json(raw_bytes)` (never `json.loads()` + `validate_python()`), and apply `pydantic.FailFast` (`py-pydantic-adts`) on large homogeneous sequence checks:

```python antipattern rule=perf-no-function-scoped-typeadapter
def parse_event_slow(raw: bytes) -> MetricEvent:
    return TypeAdapter(MetricEvent).validate_json(raw)
```

2. **`rpds.HashTrieMap` vs `MappingProxyType`:** Copying `MappingProxyType` (`O(N)`) runs **`1,754x` slower** than `rpds.HashTrieMap` (`O(log32 N)` structural sharing) across 200 functional updates on 2,000 keys.
3. **Stream lines (`perf-no-readlines-in-loop`), join chunks in `O(N)` (`perf-no-quadratic-str-concat-in-loop`), and use `frozenset` (`O(1)`) lookups:** Never iterate `.readlines()` or accumulate strings/bytes with `+=` in loops (use `StreamSummary` in `assets/shard_reduction_benchmarks.py`).

## 4. Multi-Core CPU Scaling & Python `3.14+` Runtime Features

| Runtime Target | Parallel / Streaming Mechanism | Contract |
| --- | --- | --- |
| **Python `3.13t` / `3.14t` (`PEP 703` / `PEP 779`)** | `ThreadPoolExecutor` + **lock-free shard-local pure reduction** (`FrozenModel` + `rpds.HashTrieMap`) | Zero per-item `Lock` contention; explicit executor join barrier before `functools.reduce`; verify `not sys._is_gil_enabled()` **after** all imports (`Py_MOD_GIL_NOT_USED`) |
| **Standard Python `3.14+` (`PEP 734`)** | **`concurrent.futures.InterpreterPoolExecutor`** *(lives in `concurrent.futures`, NOT `concurrent.interpreters`!)* | True multi-core parallelism with isolated per-interpreter GILs; pass immutable `bytes`/primitives across subinterpreters |
| **Python `3.14+` (`PEP 784`)** | **`from compression import zstd`** (`zstd.open`, `ZstdCompressor`, `ZstdDict`) | Stdlib Zstandard (`3x–5x` faster than `gzip`); fallback to `zstandard` on `3.12`–`3.13` |
| **Numeric / Tabular ETL** | `polars`, `pyarrow`, `numpy` | Keep million-row columnar scans out of Python object loops |

See [Free-Threading, Zstd & Subinterpreters](references/free-threading-zstd-subinterpreters.md) for runnable `3.13t`/`3.14t` and `3.14` recipes.

## 5. Enforced `ast-grep` Rule Pack (`assets/ast-grep/`)

| Rule ID | Severity | Structural Defect Caught |
| --- | --- | --- |
| `perf-no-function-scoped-typeadapter` | `warning` | `TypeAdapter(...)` constructed inside an uncached function/coroutine |
| `perf-no-readlines-in-loop` | `warning` | Iterating over `.readlines()` or `.read_text().splitlines()` in a loop/comprehension |
| `perf-no-quadratic-str-concat-in-loop` | `warning` | Quadratic `+=` `str` or `bytes` concatenation inside `for`/`while` loops |

## Harmless Invocation

Example: `py-performance profile my_pkg --help cold start and scan src/ for hot-loop allocation bottlenecks`.

Run `python3 -B -X importtime`, read-only `cProfile`, and `ast-grep scan --config plugins/artagon-python/skills/py-performance/assets/ast-grep/sgconfig.yml` without modifying files. Report `mutations=none`.

## Output Contract

- Baseline and post-change measurements (`-X importtime` ms, `scalene`/`memray`/`py-spy`/`tracemalloc` metrics, or `pytest-benchmark` ops/sec).
- Data-layout, streaming, `zstd`, `InterpreterPoolExecutor`, or lock-free `3.13t`/`3.14t` shard-reduction changes applied.
- Post-import `sys._is_gil_enabled()` / `Py_MOD_GIL_NOT_USED` verification status (or `not checked` if `3.13t`/`3.14t`/`3.14` runtime was not executed).
