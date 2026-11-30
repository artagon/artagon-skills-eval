---
name: py-craft-refactor
description: "Refactors, simplifies, and modernizes Python 3.12-3.14 modules into pure comprehensions, closed algebraic states, clean PEP 8 style, and existing FCIS layers. Use when untangling monoliths, extracting pure domain modules, breaking circular imports, flattening nested if/else or tangled cyclomatic/cognitive complexity with C90 match splitting, pruning unused dead code or duplicate clones with vulture_whitelist, fixing anti-patterns, pitfalls, deprecations, datetime.utcnow, or mutable globals using Final/frozenset, splitting God-modules, standardizing UPPER_SNAKE_CASE naming, Google docstrings, codemods, mutable defaults, finally jumps, boolean blindness, zip, batched, pairwise, copy.replace, or upgrading legacy APIs. Do not use for type design (py-type-design), test suites (py-testing), pyproject or hooks (py-quality-gates), or PR verdicts (py-review)."
license: Apache-2.0 AND MIT
compatibility: 'Requires Python 3.12+ (3.13+ for copy.replace and itertools.batched strict mode; 3.14+ for PEP 750 t-strings and compression.zstd), ruff, ast-grep, and optional vulture, radon, and ripwire (with rg or git grep fallback).'
metadata:
  owner: artagon
  version: "3.0.0"
---

# Python Functional Craftsmanship, Refactoring & Modernization

Skill marker: `artagon-python/py-craft-refactor/v3`.

Refactor and modernize Python `3.12`–`3.14+` modules into pure, low-complexity (`C90 <= 8`), deeply immutable dataflows, closed algebraic state machines, and Functional Core / Imperative Shell (FCIS) boundaries without altering observable behavior.

## Reference Routing

Read only the reference matching the active refactoring task:

| Task | Reference / Asset |
| --- | --- |
| Pure dataflows, boolean-blindness ADT splits, literal-subset `match`, dead-code sweeps, naming & docstrings | [Purity, Complexity & Style](references/purity-complexity-and-style.md) |
| Multi-module FCIS extraction, blast-radius discovery, Hypothesis differential oracles, safe `ast-grep` codemods | [FCIS Extraction & Codemods](references/fcis-extraction-and-codemods.md) |
| Python `3.12`–`3.14+` runtime upgrades (`copy.replace`, `Path.walk`, PEP 750 `t-strings`, PEP 765, PEP 784 `zstd`) | [Python 3.12-3.14 Upgrades](references/python-312-314-upgrades.md) |
| Dual-checker verified reference implementation (`mypy --strict`, `basedpyright`, `C90 <= 8`) | [craft_patterns.py](assets/craft_patterns.py) |
| Live-tested `5`-rule `craft-*` structural lint suite | [ast-grep sgconfig.yml](assets/ast-grep/sgconfig.yml) |

## Core Craftsmanship Principles

1. **Replace imperative accumulators with pure comprehension pipelines:** Build `tuple(...)`, `frozenset(...)`, and `MappingProxyType({...})` values directly. Pair sequences with `zip(a, b, strict=True)` (never silent-truncating bare `zip`), chunk with `itertools.batched(xs, n, strict=True)` (`3.13+`), and compute adjacent deltas with `itertools.pairwise(xs)`.
2. **Eliminate complexity at the type level first:** Before splitting branches mechanically, replace boolean-blind flags and optional-product bags (`status: str`, `paid_at: datetime | None`, `refund_ref: str | None`) with closed discriminated frozen ADTs (`PendingPayment | SettledPayment | RefundedPayment`) and pure transition functions.
3. **Keep every function `C90 <= 8` and every module `<= 300` LOC:** Split large `StrEnum` / union `match` blocks across typed `Literal[...]` subset helpers (citing `py-type-design` for exhaustiveness, guarded-`case`, and `assert_never` rules), and replace `setattr()` / `delattr()` mutation loops with `dataclasses.replace()`, `copy.replace()` (`3.13+`), or validated `.evolve()` (citing `py-pydantic-adts` — never substitute `copy.replace()` for Pydantic models with `@model_validator`).
4. **Freeze module-level constants for isolation and `3.13t`/`3.14t` safety:** Annotate module tables with `Final` AND wrap values in `MappingProxyType`, `frozenset`, or `tuple`. Bare `Final[list[str]] = [...]` prevents name rebinding only and still mutates across tests and free-threaded workers.
5. **Verify before deleting dead code or applying codemods:** Combine `ruff check --select F401,F841,ERA,PIE` with `vulture --min-confidence 80`, then verify `__all__`, entry points, `pluggy` hooks, `pytest` fixtures, and Pydantic validators via optional `ripwire` (falling back to `rg` or `git grep` when `ripwire` is absent).
6. **Restrict `ast-grep` `fix:` to provably lossless rewrites:** Never attach an unconditional `fix:` that can break quoted forward references (`Optional["Node"]` -> `"Node" | None` raises `TypeError` without deferred annotations) or add missing imports.

## Refactoring Workflow

1. **Measure baseline before editing:** Record existing test status, `ruff check` (`C90`), `radon cc -n C` hotspots (using the canonical exit-safe guard owned by `py-quality-gates`), and module line counts (`> 300` LOC).
2. **Map callers and blast radius:** Run `ripwire . --callers=<symbol>` when installed, or fall back to `rg -n '\b<symbol>\b' src tests` / `git grep -n '<symbol>'`. Inspect `__all__` and `pyproject.toml` entry points before moving or deleting symbols.
3. **Establish a differential equivalence oracle:** Before rewriting complex pure logic or extracting a `domain/` core, add a Hypothesis `@given` differential test comparing the legacy implementation against the refactored candidate across edge cases (see `py-testing` for canonical differential oracle harnesses).
4. **Transform in small verified steps:**
   - Remove dead code and commented-out blocks (`ERA001`), freeze mutable defaults and module globals, and eliminate `setattr()` / `finally` control-flow jumps.
   - Decompose boolean blindness into closed frozen ADTs, convert accumulator loops to pure comprehensions, and split `> 300` LOC monoliths along inward FCIS boundaries (`cli|api -> shell -> ports -> domain`, citing `py-functional-arch`).
   - Upgrade runtime stdlib calls (`Path.walk()`, `copy.replace()`, `datetime.now(UTC)`, `3.14+` `t-strings` / `compression.zstd`) only within the repository's declared `requires-python` floor (citing `py-type-design` for PEP 649/749 `annotationlib` vs `from __future__ import annotations`).
5. **Verify with structural and static gates:**

```bash
set -euo pipefail
ast-grep scan --config plugins/artagon-python/skills/py-craft-refactor/assets/ast-grep/sgconfig.yml src/
ruff check src tests
ruff format --check src tests
mypy
basedpyright
```

## Bundled `ast-grep` Rule Pack (`5` Rules)

| Rule ID | Severity | What It Enforces | Auto-Fix Policy |
| --- | --- | --- | --- |
| `craft-no-mutable-default-args` | `error` | Bans `[]`, `{}`, `{...}`, `list()`, `dict()`, `set()` parameter defaults | Manual (choose `None`, `()`, `frozenset()`, or `MappingProxyType`) |
| `craft-no-mutable-module-globals` | `error` | Bans mutable module-scope `list`/`dict`/`set` bindings (exempts `__all__`) | Manual (freeze with `Final` + immutable container) |
| `craft-no-dynamic-attr-mutation` | `error` | Bans `setattr()` and `delattr()` dynamic mutation loops | Manual (`dataclasses.replace`, `copy.replace`, or `.evolve()`) |
| `craft-no-control-flow-in-finally` | `error` | Bans `return`, `break`, `continue` exiting `finally:` (PEP 765) | Manual (preserve active exceptions and `CancelledError`) |
| `craft-no-legacy-optional-or-union` | `warning` | Flags `Optional[T]` and `Union[...]` in type positions | **Advisory only — no `fix:`** (protects `Optional["Node"]` forward refs) |

## Quick Anti-Pattern Check

```python antipattern rule=craft-no-mutable-default-args
def append_scope(name: str, scopes: list[str] = []) -> list[str]:
    scopes.append(name)
    return scopes
```

Replace with immutable tuples and pure return values:

```python recipe tier=1 requires=3.12
from __future__ import annotations


def with_scope(name: str, scopes: tuple[str, ...] = ()) -> tuple[str, ...]:
    """Return a new immutable scope tuple containing name."""
    return (*scopes, name)
```

## Non-Owner Boundaries

- Static `pyproject.toml` tool configs (`[tool.*]`), `radon` exit guards, and Git hooks live in `py-quality-gates`.
- PEP 695–749 typing semantics, `assert_never` exhaustiveness, and `from __future__` transition policy live in `py-type-design`.
- FCIS layer design and `AppContext` ports live in `py-functional-arch`.
- Hypothesis differential oracle harnesses and mutation suites live in `py-testing`.
- Read-only PR diff verdicts live in `py-review`.

## Harmless invocation

Example: `py-craft-refactor analyze complexity hotspots and dead code in src/my_pkg/service.py`.

Inspect the module with `ruff check --select C90,F401,F841,ERA,PIE`, `vulture --min-confidence 80`, and `ast-grep scan --config assets/ast-grep/sgconfig.yml`, then propose an ADT and pure-comprehension refactoring plan without modifying files. Report `mutations=none`.

## Output contract

Return for every craftsmanship or refactoring engagement:

- Complexity and dead-code baseline (`C90`, `radon cc -n C`, `> 300` LOC files, `vulture` findings verified against workspace callers).
- Concrete algebraic/functional transformations applied (or planned) with preserved invariants.
- Verification results (`ast-grep`, `ruff`, `mypy`, `basedpyright`, differential Hypothesis tests) and any remaining risk.
