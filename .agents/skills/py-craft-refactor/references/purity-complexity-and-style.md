# Purity, Algebraic Complexity & Authoring Conventions

Use this reference when simplifying a single Python `3.12`–`3.14+` module: eliminating mutable accumulator loops, decomposing boolean blindness into closed ADTs, splitting high-complexity `match` blocks, pruning dead code, and applying non-automated naming and docstring conventions.

## 1. Pure Comprehension & Iterator Dataflows

Replace imperative accumulator loops (`out = []; for x in xs: ... out.append(...)`) and mixed callback loops with pure expressions returning `tuple`, `frozenset`, or `MappingProxyType`. Keep I/O callbacks in `shell/`, outside pure `domain/` transforms.

| Legacy Imperative Pattern | Modern Pure Replacement (`3.12`–`3.14+`) | Invariant Gained |
| --- | --- | --- |
| `zip(keys, values)` | `zip(keys, values, strict=True)` (`3.10+`) | Raises `ValueError` instead of silently dropping trailing items |
| Manual slice loop `range(0, len(xs), n)` | `itertools.batched(xs, n)` (`3.12+`) / `strict=True` (`3.13+`) | Rejects unexpected partial trailing chunks when `strict=True` |
| `for i in range(len(xs) - 1): xs[i+1] - xs[i]` | `tuple(b - a for a, b in itertools.pairwise(xs))` | Eliminates off-by-one index arithmetic |
| `res = {}; for k, v in ...: res[k] = v` | `MappingProxyType({k: v for ...})` | Prevents accidental downstream mutation across callers and threads |
| `setattr(obj, field, val)` loop | `dataclasses.replace(obj, ...)` / `copy.replace(obj, ...)` (`3.13+`) | Preserves frozen dataclasses and static checker rename safety |

```python recipe tier=2 requires=3.12
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import batched, pairwise
from types import MappingProxyType


@dataclass(frozen=True, slots=True, kw_only=True)
class BatchSummary:
    normalized: tuple[str, ...]
    skipped_count: int
    chunks: tuple[tuple[str, ...], ...]
    step_deltas: tuple[int, ...]


def normalize_batch(
    raw_items: Sequence[str],
    chunk_size: int,
    metrics: Sequence[int],
) -> BatchSummary:
    """Transform raw strings and metric samples purely without mutating inputs."""
    cleaned = tuple(text for item in raw_items if (text := item.strip()))
    skipped = len(raw_items) - len(cleaned)
    chunks = tuple(batched(cleaned, chunk_size))
    deltas = tuple(curr - prev for prev, curr in pairwise(metrics))
    return BatchSummary(
        normalized=cleaned,
        skipped_count=skipped,
        chunks=chunks,
        step_deltas=deltas,
    )


def index_strict(keys: Sequence[str], values: Sequence[int]) -> Mapping[str, int]:
    """Build a read-only lookup table failing fast on length mismatch."""
    return MappingProxyType(dict(zip(keys, values, strict=True)))
```

On Python `3.13+`, pass `strict=True` to `itertools.batched(items, width, strict=True)` whenever fixed-width blocks are mandatory:

```python recipe tier=2 requires=3.13
from __future__ import annotations

from collections.abc import Sequence
from itertools import batched


def fixed_pairs(tokens: Sequence[str]) -> tuple[tuple[str, ...], ...]:
    """Chunk tokens into exact 2-element tuples, failing on odd lengths."""
    return tuple(batched(tokens, 2, strict=True))
```

## 2. Algebraic State Decomposition (Eliminating Boolean Blindness)

High cyclomatic complexity (`C90 > 8`) often stems from packing mutually exclusive lifecycle states into one flat class with nullable fields (`status: str`, `paid_at: datetime | None`, `refund_id: str | None`). Every caller then pays repeated `if order.paid_at is not None:` checks.

Factor impossible combinations out of the type system using a closed union of frozen state records and pure transition functions (see `py-pydantic-adts` for Pydantic `Field(discriminator=...)` wire models and `py-type-design` for exhaustiveness and guarded-`case` rules):

```python recipe tier=2 requires=3.12
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import assert_never


@dataclass(frozen=True, slots=True, kw_only=True)
class PendingOrder:
    order_id: str
    amount_cents: int


@dataclass(frozen=True, slots=True, kw_only=True)
class PaidOrder:
    order_id: str
    amount_cents: int
    paid_at: datetime
    receipt_id: str


@dataclass(frozen=True, slots=True, kw_only=True)
class RefundedOrder:
    order_id: str
    amount_cents: int
    receipt_id: str
    refund_id: str


type OrderState = PendingOrder | PaidOrder | RefundedOrder


def mark_paid(order: PendingOrder, paid_at: datetime, receipt_id: str) -> PaidOrder:
    """Transition a pending order into a paid state without optional None checks."""
    return PaidOrder(
        order_id=order.order_id,
        amount_cents=order.amount_cents,
        paid_at=paid_at,
        receipt_id=receipt_id,
    )


def audit_reference(state: OrderState) -> str:
    """Extract a stable audit label using nested and OR structural patterns."""
    match state:
        case PendingOrder(order_id=oid):
            return f"pending:{oid}"
        case PaidOrder(receipt_id=ref) | RefundedOrder(receipt_id=ref):
            return f"settled:{ref}"
    assert_never(state)
```

## 3. Literal-Subset `match` Splitting & `<= 300` LOC Modules

When a closed `StrEnum` has `> 6` members, a single `match` exceeds McCabe `C90 <= 8`. Split dispatch into typed `Literal[...]` subsets so every function stays `CC <= 6` while preserving full `assert_never` exhaustiveness (see `assets/craft_patterns.py` for the full dual-checker verified module):

```python fragment requires=3.12
type _CoreTarget = Literal[Target.CLI, Target.API, Target.WORKER]
type _OpsTarget = Literal[Target.METRICS, Target.AUDIT, Target.ADMIN]


def route_target(target: Target) -> str:
    match target:
        case Target.CLI | Target.API | Target.WORKER:
            return _route_core(target)
        case Target.METRICS | Target.AUDIT | Target.ADMIN:
            return _route_ops(target)
    assert_never(target)
```

Never mutate objects dynamically in a hydration loop with `setattr()` or `delattr()`:

```python antipattern rule=craft-no-dynamic-attr-mutation
def patch_config(cfg: object, updates: dict[str, object]) -> None:
    for key, val in updates.items():
        setattr(cfg, key, val)
```

When a module grows past `300` LOC, split by responsibility along cohesive seams (`types.py`, `rules.py`, `render.py`) rather than arbitrary alphabetical halves, and re-export the public facade via explicit `__all__`.

## 4. Dead-Code Sweeps & Immutable Module Constants

Run deterministic static pruning first, then verify before deleting:

```bash
set -euo pipefail
ruff check --select F401,F841,ERA,PIE src tests
vulture src --min-confidence 80
```

Complete all four pre-deletion checks before removing any `vulture`-flagged symbol:

1. **Public exports:** Inspect `__all__` in the module and package `__init__.py`.
2. **Framework discovery:** Check `[project.scripts]`, `[project.entry-points]`, `pluggy` `@hookimpl`, Pydantic `@field_validator`/`@model_validator`, and `pytest` fixtures. Record genuine framework hooks in `vulture_whitelist.py` rather than disabling `vulture`.
3. **Unwired-caller bugs:** Confirm the symbol is truly obsolete rather than a forgotten call site from an incomplete feature.
4. **Commented-out code (`ERA001`):** Delete commented-out code unconditionally; Git history retains prior versions.

Freeze every module-level table or collection so tests and free-threaded `3.13t`/`3.14t` workers share zero mutable state:

```python antipattern rule=craft-no-mutable-module-globals
DEFAULT_HEADERS: Final[dict[str, str]] = {"Accept": "application/json"}
```

```python fragment requires=3.12
DEFAULT_HEADERS: Final[Mapping[str, str]] = MappingProxyType({"Accept": "application/json"})
ALLOWED_FORMATS: Final[frozenset[str]] = frozenset({"json", "text"})
DEFAULT_ORDER: Final[tuple[str, ...]] = ("lint", "typecheck", "test")
```

For repeated code blocks, apply the **Rule of Three**: duplicate once while a seam is unclear; extract a typed PEP 695 helper on the third copy using `ast-grep` structural search or optional `ripwire` clone analysis instead of legacy `pylint`/`astroid`.

## 5. Non-Automated Naming, Header Order & Type-Free Docstrings

Ruff enforces formatting (`100`-char lines) and import sorting mechanically (configured in `py-quality-gates`). Apply these semantic conventions by hand:

- **Module header order:** (1) one-line module docstring, (2) `from __future__ import annotations` (for `3.12`–`3.13` packages; see `py-type-design` for `>=3.14`-only policy), (3) stdlib / third-party / local absolute imports, (4) `Final` immutable module constants, (5) public types and functions, (6) explicit `__all__` on package facades.
- **Naming:** `lower_snake_case` functions and variables, `PascalCase` classes, `UPPER_SNAKE_CASE` `Final` constants, `is_`/`has_`/`can_` boolean predicates, descriptive domain nouns (never `d`, `tmp`, `mgr`, `util`).
- **Type-free Google docstrings:** State *what* the callable guarantees and *when* it raises, without repeating parameter or return types already declared in annotations:

```python recipe tier=1 requires=3.12
from __future__ import annotations


def parse_window(start_line: int, end_line: int) -> tuple[int, int]:
    """Normalize an inclusive 1-indexed line range.

    Args:
        start_line: First line included in the slice (must be >= 1).
        end_line: Last line included in the slice (must be >= start_line).

    Returns:
        Validated inclusive ``(start_line, end_line)`` bounds.

    Raises:
        ValueError: If bounds are non-positive or inverted.
    """
    if start_line < 1 or end_line < start_line:
        raise ValueError("invalid line window")
    return (start_line, end_line)
```
