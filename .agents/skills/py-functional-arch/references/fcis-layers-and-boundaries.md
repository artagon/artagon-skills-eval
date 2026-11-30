# FCIS Layers, 6-Contract Architecture Semantics, and Module Boundaries

Normative layer direction, pure total-function contracts, 6-contract `import-linter`
architecture semantics, explicit absolute imports, `__all__` public facades, and `<= 300`
LOC splitting rules. Canonical `[tool.importlinter]` TOML belongs solely to
`py-quality-gates`; `uv` package/workspace scaffolding belongs solely to `py-packaging-uv`.

## Contents

- [1. FCIS Layer Semantics and Ownership Boundaries](#1-fcis-layer-semantics-and-ownership-boundaries)
- [2. Six-Contract Architectural Boundary Model (`import-linter`)](#2-six-contract-architectural-boundary-model-import-linter)
- [3. Explicit Absolute Imports, `__all__` Facades, and Pure Total Functions](#3-explicit-absolute-imports-__all__-facades-and-pure-total-functions)
- [4. Module Split Heuristics (`<= 300` LOC) and Seam Routing](#4-module-split-heuristics--300-loc-and-seam-routing)

## 1. FCIS Layer Semantics and Ownership Boundaries

Organize every package under `src/<pkg>/` (with PEP 561 `py.typed`) into strict inward
layers so pure business rules remain testable in microseconds with zero I/O mocks:

| Layer | Allowed Dependencies | Forbidden Dependencies | Primary Contents |
| --- | --- | --- | --- |
| `domain/` | Python stdlib (pure types/math/collections), `pydantic` (Tier 1+), `rpds` (Tier 2+) | `ports/`, `shell/`, `cli/`, `api/`, HTTP, ORM, CLI, logging, `subprocess`, `pluggy`, ambient clock/env/UUID calls | Frozen ADTs, pure total rules, `Result`/`DomainError` types |
| `ports/` | `domain/`, pure `typing.Protocol`, `pluggy.HookspecMarker` | `shell/`, `cli/`, `api/`, concrete I/O drivers (`httpx`, `sqlalchemy`, `boto3`) | Narrow PEP 695 Effect `Protocol` interfaces, `AppContext`, hookspecs |
| `shell/` | `ports/`, `domain/`, concrete I/O libraries (`httpx`, `sqlalchemy`, `structlog`, `pluggy`) | `cli/`, `api/`, cross-importing unrelated sibling adapters | Repository/HTTP/FS/subprocess adapters, `bootstrap.py` (`py-config`), lazy `entry_points()` loaders |
| `cli/` or `api/` | `shell/`, `ports/`, `domain/`, Typer/Rich or FastAPI/Starlette | Re-implementing domain rules or ORM queries inline | Thin entrypoints consuming `AppContext` via `ctx.obj` (`py-cli`) or `lifespan` (`py-fastapi`) |
| `shims/` *(optional Tier 0)* | Python stdlib only (`python3 -I -S -B`) | **All** third-party packages (`pydantic`, `typer`, `rich`, `rpds`, `structlog`) | `<50 ms` subprocess hot-path shims (`py-cli`) |

Notice the separation of ownership for `AppContext` and its wiring:
- **`py-functional-arch` owns the `AppContext` type design** (frozen slotted dataclass holding narrow `Protocol` ports, never a Pydantic `BaseModel` with `arbitrary_types_allowed=True`).
- **`py-config` owns the Composition Root (`bootstrap.py`)** that constructs `AppContext` from frozen `BaseSettings`, wires `ExitStack`/`AsyncExitStack` lifecycles (`py-concurrency`), and binds telemetry/secret vaults without `@lru_cache` global singletons.

## 2. Six-Contract Architectural Boundary Model (`import-linter`)

In Tier-3 single packages and multi-package workspaces, enforce all six architectural
contracts mechanically via `uv run --frozen lint-imports` (author the canonical
`[tool.importlinter]` TOML in `py-quality-gates`; never duplicate `[tool.*]` blocks in
domain docs):

1. **Contract 1 — Inward FCIS Layers (`type = "layers"`):** Enforce strict top-down flow `cli` (and `api`) -> `shell` -> `ports` -> `domain`. Lower layers must never import higher layers, preventing `domain/` or `ports/` from coupling to transport frameworks.
2. **Contract 2 — Domain I/O & Framework Isolation (`type = "forbidden"`):** Forbid `domain/` from importing I/O, transport, ORM, logging, or plugin frameworks (`fastapi`, `starlette`, `typer`, `rich`, `click`, `sqlalchemy`, `httpx`, `requests`, `aiohttp`, `subprocess`, `socket`, `pluggy`, `structlog`). Reinforced at file-scan time by `arch-no-io-framework-imports-in-domain`.
3. **Contract 3 — Ports Concrete-Driver Isolation (`type = "forbidden"`):** Forbid `ports/` from importing concrete adapter drivers (`sqlalchemy`, `httpx`, `psycopg`, `asyncpg`, `redis`, `boto3`). Ports declare structural `Protocol` shapes over domain types only.
4. **Contract 4 — Tier-0 Hot-Path Shim Isolation (`type = "forbidden"`):** Forbid `shims/` from importing any third-party package (`pydantic`, `typer`, `rich`, `rpds`, `structlog`, `expression`) so `<50 ms` `python3 -I -S -B` entrypoints stay pure stdlib.
5. **Contract 5 — Sibling Adapter Independence (`type = "independence"`):** Ensure sibling adapters inside `shell/` (for example, `shell.http_client`, `shell.persistence`, `shell.fs_store`) never import each other directly; coordinate them only through `ports/` interfaces and `AppContext`.
6. **Contract 6 — Core-vs-Shell Workspace Separation (`type = "forbidden"` / `layers`):** In multi-package workspaces (`py-packaging-uv`), ensure core domain packages never import CLI, HTTP, or optional plugin adapter packages, and keep tests in a parallel top-level `tests/` tree outside `src/`.

Because `import-linter` inspects module imports only (and `domain/` legitimately imports
`datetime`, `uuid`, and `pathlib` for type annotations), pair Contract 2 with
`arch-no-ambient-clock-uuid-in-domain` to block impure runtime calls (`datetime.now()`,
`uuid4()`, `uuid7()`, `os.environ`, `Path.cwd()`) while keeping pure annotations legal.

## 3. Explicit Absolute Imports, `__all__` Facades, and Pure Total Functions

1. **Explicit absolute imports everywhere (including `__init__.py`):** Avoid single-dot (`.models`) and parent-relative (`..domain`) imports so module moves never break resolution and `import-linter` graphs stay unambiguous.
2. **Lightweight `__init__.py` facades with explicit `__all__`:** Export only the public contract; never eagerly import heavy CLI, ORM, or HTTP subtrees in root `__init__.py` (protects `<100 ms` `--help` budgets in `py-cli`).
3. **Total functions over partial indexing/casting:** Inside `domain/`, validate boundaries once (`py-pydantic-adts`) or return explicit `Result[T, E]` / `T | None` (`py-errors`) rather than risking unhandled `KeyError`, `IndexError`, or `ValueError` on `mapping[k]`, `seq[0]`, or `int(raw)`:

```python recipe tier=1 requires=3.12
from __future__ import annotations

from collections.abc import Mapping, Sequence

__all__ = [
    "first_or_none",
    "lookup_rate_bps",
]


def first_or_none[T](items: Sequence[T]) -> T | None:
    """Total accessor avoiding IndexError on empty sequences."""
    return items[0] if items else None


def lookup_rate_bps(
    rates: Mapping[str, int],
    tier_code: str,
    *,
    default_bps: int = 0,
) -> int:
    """Total mapping lookup avoiding KeyError and never mutating caller state."""
    return rates.get(tier_code, default_bps)
```

## 4. Module Split Heuristics (`<= 300` LOC) and Seam Routing

Keep every module focused on one cohesive responsibility and split before `300` LOC:

| Smell / Signal | Clean FCIS Split |
| --- | --- |
| Models + boundary parsers + wire formatters in one file | `domain/models.py`, `domain/rules.py`, `shell/formatters.py` |
| Multiple unrelated adapters in `shell/adapters.py` | `shell/http_adapter.py`, `shell/persistence/repo.py`, `shell/fs_adapter.py` |
| Constructor taking `7+` collaborator ports | Decompose into cohesive per-workflow command handlers |
| Shared dumping ground `utils.py` / `helpers.py` | Move each pure helper beside its owning domain ADT or port |
| ORM `DeclarativeBase` models imported outside persistence | Confine `Mapped`/`mapped_column` strictly to `shell/persistence/` (`py-persistence`) |
| Monolith needing incremental FCIS extraction | Follow differential-oracle extraction workflow in `py-craft-refactor` + `py-testing` |
