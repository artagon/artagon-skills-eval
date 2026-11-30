# Python 3.12 to 3.14+ Runtime & Stdlib Upgrades

Use this reference when modernizing existing Python codebases across `3.12`, `3.13`, and `3.14+`. Always gate each upgrade on the package's declared `requires-python` floor in `pyproject.toml` and verify with dual strict type checkers (`mypy --strict`, `basedpyright`).

## 1. Version-Gated Upgrade Matrix

| Upgrade Target | Minimum Python | Legacy Pattern | Modern Replacement | Notes / Owner |
| --- | --- | --- | --- | --- |
| Directory traversal | `3.12+` | `os.walk(root)` | `Path(root).walk()` | Yields `(Path, list[str], list[str])` cleanly |
| UTC timestamps | `3.12+` | `datetime.utcnow()` / `timezone.utc` | `datetime.now(UTC)` (`from datetime import UTC`) | Naive `utcnow()` is deprecated |
| Strict chunking | `3.13+` | Manual slice loops / `batched()` unchecked | `itertools.batched(xs, n, strict=True)` | Raises `ValueError` on short trailing chunk |
| Unified immutable copy | `3.13+` | Per-type `._replace()` / `dataclasses.replace()` | `copy.replace(obj, **changes)` | Works on frozen dataclasses, `NamedTuple`, `datetime`; **never** use on Pydantic `BaseModel` with validators (`py-pydantic-adts`) |
| Globstar path matching | `3.13+` | `fnmatch` / manual regex on `Path` | `path.full_match("**/domain/*.py")` | Supports recursive `**` cleanly |
| Deferred annotations | `3.14+` | `from __future__ import annotations` + `eval` | PEP 649/749 `annotationlib.get_annotations()` | Keep `__future__` while supporting `3.12`–`3.13`; see `py-type-design` for full policy |
| Safe template interpolation | `3.14+` | `f"SELECT ... {x}"` / custom string builders | PEP 750 `string.templatelib.Template` (`t"..."`) | Separates static strings from `Interpolation` values; use `LiteralString` on `3.12`–`3.13` (`py-security`) |
| `finally:` jump elimination | `3.14+` (`3.12+` lint) | `return` / `break` / `continue` inside `finally:` | Refactor control flow out of `finally:` | PEP 765 emits **`SyntaxWarning`** on `3.14+` (not a `SyntaxError` unless `-W error` or `craft-no-control-flow-in-finally` enforces it!) |
| Stdlib Zstandard | `3.14+` | External `zstandard` C wheel | `from compression import zstd` (PEP 784) | Zero third-party dependency on `3.14+`; see `py-performance` for throughput tuning |
| Type narrowing upgrade | `3.13+` (`typing_extensions` `3.12`) | `TypeGuard[T]` on iff predicates | PEP 742 `TypeIs[T]` | Only when predicate holds **if and only if** value is `T` (`py-type-design`) |

## 2. Python 3.12-3.13 Stdlib Refactors (`Path.walk`, `copy.replace`, `Path.full_match`)

Replace `os.walk` string-joining loops and `fnmatch` path filters with `Path.walk()` (`3.12+`):

```python recipe tier=1 requires=3.12
from __future__ import annotations

from pathlib import Path


def collect_python_sources(root: Path) -> tuple[Path, ...]:
    """Walk root via Path.walk(), pruning cache directories cleanly."""
    found: list[Path] = []
    for dirpath, dirnames, filenames in root.walk():
        dirnames[:] = sorted(d for d in dirnames if d not in {".git", ".venv", "__pycache__"})
        for name in sorted(filenames):
            if name.endswith(".py"):
                found.append(dirpath / name)
    return tuple(found)
```

On Python `3.13+`, unify immutable updates across frozen dataclasses, `NamedTuple`, and `datetime` values with `copy.replace()`, and match recursive path patterns with `Path.full_match()`:

```python recipe tier=2 requires=3.13
from __future__ import annotations

import copy
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path


@dataclass(frozen=True, slots=True, kw_only=True)
class ReleaseStamp:
    version: str
    built_at: datetime


def bump_stamp(stamp: ReleaseStamp, version: str) -> ReleaseStamp:
    """Update immutable dataclass and datetime fields uniformly via copy.replace()."""
    rounded = copy.replace(stamp.built_at.astimezone(UTC), microsecond=0)
    return copy.replace(stamp, version=version, built_at=rounded)


def is_domain_module(path: Path) -> bool:
    """Check recursive globstar path membership using Path.full_match()."""
    return path.full_match("**/domain/**/*.py")
```

## 3. PEP 765 `finally:` Control-Flow Ban (`SyntaxWarning` Caveat)

In Python `3.14`, PEP 765 causes `return`, `break`, and `continue` exiting a `finally:` block to emit a **`SyntaxWarning`** at compile time — it does **not** fail automatically unless Python runs with `-W error::SyntaxWarning` or CI enforces `craft-no-control-flow-in-finally`. Even on `3.12`–`3.13`, escaping `finally:` silently discards active exceptions including `asyncio.CancelledError`:

```python antipattern rule=craft-no-control-flow-in-finally
def read_count(items: list[int]) -> int:
    try:
        raise ValueError("corrupt stream")
    finally:
        return len(items)
```

Refactor cleanup so `finally:` performs cleanup only and returns happen outside the `finally:` block:

```python recipe tier=1 requires=3.12
from __future__ import annotations

from collections.abc import Callable


def run_with_cleanup(work: Callable[[], int], cleanup: Callable[[], None]) -> int:
    """Return from try while keeping finally free of jump statements."""
    try:
        return work()
    finally:
        cleanup()
```

## 4. Python 3.14+ Upgrades: PEP 750 `t-strings`, PEP 784 `compression.zstd`, & PEP 649

### PEP 750 `t-strings` (`string.templatelib.Template`, `3.14+`)

Use PEP 750 template strings (`t"..."`) on `>=3.14` packages to structurally separate static literal fragments from interpolated runtime values (for `3.12`–`3.13`, use `typing.LiteralString` patterns owned by `py-security`). Notice zero `Any`:

```python recipe tier=2 requires=3.14
from __future__ import annotations

from dataclasses import dataclass
from string.templatelib import Interpolation, Template


@dataclass(frozen=True, slots=True, kw_only=True)
class BoundCommand:
    sql: str
    params: tuple[object, ...]


def compile_bound_query(template: Template) -> BoundCommand:
    """Compile a PEP 750 t-string into positional SQL placeholders and bound values."""
    parts: list[str] = []
    params: list[object] = []
    for item in template:
        if isinstance(item, Interpolation):
            params.append(item.value)
            parts.append(f"${len(params)}")
        else:
            parts.append(item)
    return BoundCommand(sql="".join(parts), params=tuple(params))


def build_user_lookup(tenant_id: str, email: str) -> BoundCommand:
    """Construct a parameterized query using Python 3.14 t-string syntax."""
    query = t"SELECT id FROM users WHERE tenant_id = {tenant_id} AND email = {email}"
    return compile_bound_query(query)
```

### PEP 784 `compression.zstd` (`3.14+`)

On `>=3.14` packages, replace third-party `zstandard` calls with stdlib `compression.zstd` for deterministic artifact and snapshot payloads (keep `zlib`/`lzma` or optional `zstandard` when supporting `3.12`–`3.13`):

```python recipe tier=2 requires=3.14
from __future__ import annotations

from compression import zstd


def roundtrip_zstd_bytes(payload: bytes, level: int = 3) -> bytes:
    """Compress and decompress bytes using Python 3.14 stdlib compression.zstd."""
    compressed = zstd.compress(payload, level=level)
    return zstd.decompress(compressed)
```

### PEP 649 / PEP 749 Deferred Annotations (`annotationlib`, `3.14+`)

- **Packages supporting `3.12`–`3.13`:** Keep `from __future__ import annotations` at the top of every module so PEP 563 stringification remains consistent across all CI Python versions.
- **Packages targeting `>=3.14` exclusively:** PEP 649 evaluates annotations lazily via `__annotate__` without stringifying them into `str`; inspect annotations with `annotationlib.get_annotations(obj, format=Format.FORWARDREF)` instead of `eval()` (see `py-type-design` for full PEP 649/749 semantics and Pydantic v2 interaction).

### Soundness Check Before Upgrading `TypeGuard` to `TypeIs`

Do **not** blindly replace every `TypeGuard[T]` with `TypeIs[T]` during a `3.13+` upgrade. `TypeIs[T]` narrows **both** `if` and `else` branches (requiring iff type membership); predicates that filter on *values* as well as types (e.g., `isinstance(val, str) and val.startswith("prod-")`) must stay `TypeGuard[str]` or return a typed `Result`/`Option` (see `py-type-design`).
