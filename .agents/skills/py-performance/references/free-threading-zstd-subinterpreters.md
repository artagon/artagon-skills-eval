# Free-Threaded Python `3.13t`/`3.14t`, `compression.zstd` & `InterpreterPoolExecutor`

Canonical recipes for lock-free functional scaling on free-threaded Python `3.13t`/`3.14t` (`PEP 703`/`779`), Python `3.14+` stdlib Zstandard streaming (`PEP 784`), and Python `3.14+` `concurrent.futures.InterpreterPoolExecutor` (`PEP 734`).

## 1. Free-Threaded Python `3.13t` / `3.14t` Lock-Free Shard Reduction (Sole Owner)

Python `3.13t` introduced experimental `--disable-gil` builds (`PEP 703`), and Python `3.14t` promotes free-threading to an officially supported build (`PEP 779`).

### Core Scaling Rules on `3.13t` / `3.14t`

1. **Never replace the GIL with a per-item `threading.Lock`:** Acquiring a shared `Lock` on every loop iteration causes severe CPU cache-line bouncing, making `4` threads slower than `1` thread!
2. **Use immutable inputs + lock-free shard-local reduction:** Partition input tuples across `ThreadPoolExecutor` workers, compute shard-local results purely into frozen slotted `@dataclass` / `FrozenModel` / `rpds.HashTrieMap` values, synchronize once at `tuple(pool.map(...))` (the explicit executor join boundary), and combine via associative `functools.reduce` (`reduce_shards_parallel` in `assets/shard_reduction_benchmarks.py`).
3. **Avoid hot shared object refcount contention:** Even read-only access to one shared Python singleton from 16 threads contends on non-immortal reference counts unless biased/deferred refcounting applies. Pass compact immutable shard slices, and propagate `ContextVar` state explicitly via `ctx = contextvars.copy_context(); pool.submit(ctx.run, fn, shard)`.
4. **Assert `not sys._is_gil_enabled()` AFTER all imports (`Py_MOD_GIL_NOT_USED`):** Importing any C, Cython, or Rust extension that has not declared `Py_MOD_GIL_NOT_USED` (or PyO3 `gil_used = false`) silently re-enables the GIL at runtime! Never force `-X gil=0` / `PYTHON_GIL=0` in production to mask an incompatible extension (risks C-heap memory corruption); instead, gate CI on `uv run --python 3.14t python -B -X gil=0` and verify post-import GIL status:

```python recipe tier=2 requires=3.12
from __future__ import annotations

import contextvars
import importlib
import sys
from collections.abc import Sequence


def verify_nogil_after_imports(module_names: Sequence[str]) -> bool:
    """Import all target extensions and return True iff the runtime keeps the GIL disabled."""
    for mod_name in module_names:
        _ = importlib.import_module(mod_name)
    probe = getattr(sys, "_is_gil_enabled", None)
    return callable(probe) and not bool(probe())


def run_in_copied_context[T](fn: object, arg: T) -> object:
    """Snapshot ContextVars cleanly before dispatching work to a 3.13t/3.14t worker thread."""
    if not callable(fn):
        msg = "fn must be callable"
        raise TypeError(msg)
    ctx = contextvars.copy_context()
    return ctx.run(fn, arg)
```

## 2. Python `3.14+` Stdlib `compression.zstd` Streaming (`PEP 784`)

Python `3.14` adds Zstandard directly to the standard library at **`compression.zstd`** (`zstd.compress`, `zstd.decompress`, `zstd.open`, `ZstdFile`, `ZstdCompressor`, `ZstdDecompressor`, `ZstdDict`, plus `tarfile`/`zipfile` Zstd modes), delivering `3x–5x` higher throughput than `gzip` for NDJSON logs, OTel span archives, and HTTP cassettes. (Target `zstandard` on PyPI only when supporting Python `3.12`–`3.13`.)

Pair `zstd.open` with bounded line streaming (`O(1)` memory) or train a reusable `ZstdDict` for small repeated JSON payloads:

```python recipe tier=1 requires=3.14
from __future__ import annotations

from collections.abc import Iterable
from compression import zstd
from pathlib import Path


def write_ndjson_zstd(path: Path, lines: Iterable[str], *, level: int = 3) -> int:
    """Stream UTF-8 NDJSON lines directly into a Python 3.14+ .zst archive."""
    count = 0
    with zstd.open(path, mode="wt", encoding="utf-8", level=level) as writer:
        for line in lines:
            _ = writer.write(line if line.endswith("\n") else f"{line}\n")
            count += 1
    return count


def iter_ndjson_zstd_non_empty(path: Path) -> tuple[str, ...]:
    """Stream decompressed UTF-8 lines in O(1) buffer memory without .readlines()."""
    with zstd.open(path, mode="rt", encoding="utf-8") as reader:
        return tuple(line.rstrip("\n") for line in reader if line.strip())


def compress_small_json_batch(
    samples: tuple[bytes, ...],
    payloads: tuple[bytes, ...],
    *,
    dict_size: int = 16_384,
) -> tuple[bytes, bytes]:
    """Train a ZstdDict on representative JSON records for high-ratio small-message storage."""
    trained = zstd.train_dict(samples, dict_size=dict_size)
    joined = b"\n".join(payloads)
    compressed = zstd.compress(joined, zstd_dict=trained)
    return trained.dict_content, compressed
```

## 3. Python `3.14+` `concurrent.futures.InterpreterPoolExecutor` (`PEP 734`)

On standard GIL-enabled Python `3.14+` builds (including deployments with C extensions that are not yet `3.14t`-safe), PEP 734 exposes **`InterpreterPoolExecutor` inside `concurrent.futures`** (note: `concurrent.interpreters` provides low-level interpreter handles, whereas **`InterpreterPoolExecutor` lives in `concurrent.futures`**, subclassing `ThreadPoolExecutor`!).

### Isolated-State Serialization Contract

Each subinterpreter owns an **isolated module namespace and per-interpreter GIL** inside the same OS process (avoiding `ProcessPoolExecutor` `fork`/`spawn` startup cost):
- **Define worker functions in an importable module (never `__main__`):** Each subinterpreter starts with an empty `__main__`; submitting a function defined in `__main__`, `-c`, or a closure raises `concurrent.interpreters.NotShareableError` during unpickling.
- **Pass only shareable/picklable immutable values:** Never pass open sockets, locks, or stateful closures across `InterpreterPoolExecutor.submit` / `.map`; serialize structured domain payloads as compact `bytes` (validated via a module-level `Final` `TypeAdapter` inside each subinterpreter):

```python recipe tier=1 requires=3.14
from __future__ import annotations

import hashlib
from collections.abc import Sequence
from concurrent.futures import InterpreterPoolExecutor


def hash_payload_digest(payload: bytes) -> tuple[int, str]:
    """Top-level pure worker function using only shareable bytes/int/str types."""
    digest = hashlib.blake2b(payload, digest_size=16).hexdigest()
    return len(payload), digest


def compute_digests_isolated(
    payloads: Sequence[bytes],
    *,
    max_workers: int = 4,
) -> tuple[tuple[int, str], ...]:
    """Execute CPU work across isolated per-interpreter GILs on Python 3.14+."""
    if isinstance(max_workers, bool) or max_workers < 1:
        msg = "max_workers must be >= 1"
        raise ValueError(msg)
    if not payloads:
        return ()
    with InterpreterPoolExecutor(max_workers=max_workers) as pool:
        return tuple(pool.map(hash_payload_digest, payloads))
```
