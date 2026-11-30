# Multi-Module FCIS Extraction & Safe `ast-grep` Codemods

Use this reference when decomposing a legacy monolith (`> 300` LOC or tangled I/O + domain logic) into Functional Core / Imperative Shell (FCIS) layers or executing cross-repository `ast-grep` structural codemods without regressions.

## 1. Five-Stage Behavior-Preserving FCIS Extraction

Follow this sequence strictly whenever refactoring across multiple modules. Do not mix behavioral feature changes with structural extraction in the same commit.

### Stage 1 — Capture Quantitative Baseline

Record objective metrics before moving a single symbol (exact `pyproject.toml` tool configs and exit-safe `radon` guards are owned by `py-quality-gates`):

1. Confirm existing unit/integration tests pass and note branch coverage on touched modules (target `>= 85%` before risky splits).
2. List functions failing `ruff check --select C90` or `radon cc -n C` and files exceeding `300` LOC.
3. Identify every I/O boundary (filesystem, network, database, clock, `os.environ`, subprocess) tangled inside business logic.

### Stage 2 — Map Blast Radius (`ripwire` Optional, `rg`/`git grep` Fallback)

Before moving, renaming, or deleting any symbol, map its callers and cross-module edges:

```bash
set -euo pipefail
# Preferred when ripwire is installed (confirm results in source):
if command -v ripwire >/dev/null 2>&1; then
  ripwire . --callers=process_order
  ripwire . --uses=OrderService
else
  # Guaranteed fallback when ripwire is unavailable:
  rg -n '\b(process_order|OrderService)\b' src tests pyproject.toml
fi
```

When `rg` is unavailable in a minimal container, substitute `git grep -n -E '\b(process_order|OrderService)\b' -- src tests pyproject.toml`. Always inspect `__all__`, `[project.scripts]`, and `[project.entry-points]` manually because static call graphs do not traverse string-based entry points.

### Stage 3 — Carve Pure `domain/` Core + Differential Oracle

Extract pure decision logic into `domain/` while keeping concrete I/O adapters in `shell/` behind narrow PEP 695 `Protocol` ports in `ports/` (see `py-functional-arch` for canonical layer contracts and `AppContext` wiring):

- Move pure data transforms, pricing/policy calculations, and state transitions into `domain/` with zero framework or I/O imports.
- Inject clocks, ID generators, repositories, and HTTP clients via explicit parameters or `ports/` protocols.
- Lock behavioral equivalence with a Hypothesis `@given` differential oracle comparing `legacy_fn(x)` against `refactored_fn(x)` over generated inputs before deleting the legacy path (see `py-testing` for canonical differential oracle patterns and Hypothesis profiles).

```python recipe tier=2 requires=3.12
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True, kw_only=True)
class InvoiceLine:
    sku: str
    qty: int
    unit_cents: int


@dataclass(frozen=True, slots=True, kw_only=True)
class InvoiceTotals:
    subtotal_cents: int
    discount_cents: int
    total_cents: int


class TaxRatePort(Protocol):
    def rate_bps(self, region: str) -> int: ...


def compute_totals(lines: Sequence[InvoiceLine], discount_bps: int) -> InvoiceTotals:
    """Pure functional core extracted from an I/O-coupled service class."""
    subtotal = sum(line.qty * line.unit_cents for line in lines)
    discount = (subtotal * discount_bps) // 10_000
    return InvoiceTotals(
        subtotal_cents=subtotal,
        discount_cents=discount,
        total_cents=subtotal - discount,
    )


def price_with_tax(
    lines: Sequence[InvoiceLine],
    discount_bps: int,
    region: str,
    tax_port: TaxRatePort,
) -> int:
    """Imperative shell step delegating pure arithmetic to compute_totals."""
    totals = compute_totals(lines, discount_bps)
    tax = (totals.total_cents * tax_port.rate_bps(region)) // 10_000
    return totals.total_cents + tax
```

### Stage 4 — Break Circular Imports Cleanly

Resolve import cycles structurally rather than hiding them with lazy function-local imports or `TYPE_CHECKING` band-aids across peer layers:

1. Move shared value objects and error ADTs downward into `domain/types.py` (leaf module with zero internal imports).
2. Invert concrete shell dependencies behind a `Protocol` in `ports/` so `domain/` never imports `shell/`.
3. Remove parent-relative imports (`from ..models import ...`) in favor of explicit absolute imports (`from my_pkg.domain.types import ...`).

### Stage 5 — Lock In Boundaries

Once extraction passes dual strict type checks (`mypy --strict`, `basedpyright`) and differential tests, lock the new layer graph with `[tool.importlinter]` contracts (owned by `py-quality-gates`; layer semantics in `py-functional-arch`).

## 2. Safe `ast-grep` Codemods (`fix:` Safety Contract)

Use `ast-grep` for cross-codebase structural migrations where regex search-and-replace is fragile (multiline calls, nested arguments, decorators).

### When `fix:` Is Permitted vs Forbidden

| Rewrite Class | Allow Automatic `fix:`? | Reason |
| --- | --- | --- |
| Local, import-neutral, semantically identical rewrite (e.g., `datetime.utcnow()` when `UTC` is already imported in a known file) | **Preview first** (`ast-grep scan` diff), then apply with review | Requires confirming the replacement symbol is in scope |
| `Optional[$T]` -> `$T \| None` across arbitrary modules | **FORBIDDEN as unconditional `fix:`** | `Optional["Node"]` -> `"Node" \| None` raises `TypeError: unsupported operand type(s) for \|: 'str' and 'NoneType'` whenever annotations evaluate eagerly |
| `model_copy(update=...)` -> `.evolve(...)` | **FORBIDDEN** | Target model may not define `.evolve()`, or updates may violate a `@model_validator` that requires explicit caller error handling |
| `setattr(obj, key, val)` -> `replace(obj, ...)` | **FORBIDDEN** | Requires static field names and caller reassignment of the returned immutable object |

### Safe Codemod Execution Loop

Always preview unified diffs before writing any bytes, run the bundled `craft-*` rule pack to catch residual smells, and re-run full static + test gates after every codemod batch:

```bash
set -euo pipefail
# 1. Preview structural matches without modifying tracked files
ast-grep run --lang python --pattern '$OBJ.model_copy(update=$PATCH)' src/

# 2. Preview an inline rule rewrite (prints diff only; zero writes)
ast-grep scan --config plugins/artagon-python/skills/py-craft-refactor/assets/ast-grep/sgconfig.yml src/

# 3. After applying a reviewed rewrite, verify AST, types, complexity, and tests
ruff check src tests
ruff format --check src tests
mypy
basedpyright
```

### Handling Legacy `Optional[T]` / `Union[A, B]` Safely

`craft-no-legacy-optional-or-union` intentionally emits an advisory `warning` with **no `fix:`**:

```python antipattern rule=craft-no-legacy-optional-or-union
def link_parent(node: Optional["Node"]) -> None:
    pass
```

Before converting flagged sites to `T | None` or `A | B`:

1. Confirm `from __future__ import annotations` is present (Python `3.12`–`3.13`) OR the package targets Python `>=3.14` (PEP 649 deferred evaluation).
2. Check for runtime `TypeAdapter(...)`, `cast(...)`, or module-level type aliases referencing stringified forward names, where `"Node" | None` still fails at runtime even with PEP 563.
3. Convert verified sites via `ruff check --select UP007,UP045 --fix` (which inspects `__future__` imports and avoids unsafe string-union rewrites) and verify with `mypy` + `basedpyright`.
