---
name: py-functional-arch
description: "Architects Python Functional Core and Imperative Shell (FCIS) layers, decoupled package structure, pure domain rules, Effect ports, and AppContext. Use when organizing or reorganizing directories, subpackages, monorepo layers, explicit dependencies without DI containers or singletons, structural fakes, MappingProxyType dispatch, ContextVar correlation scopes, pluggy hookspecs, __all__ facades, hexagonal boundaries, repository seams, shims, adapter independence, or YAGNI composable abstractions. Do not use for static type variance (py-type-design), uv package scaffolding (py-packaging-uv), or BaseSettings bootstrap wiring (py-config)."
license: "Apache-2.0 AND MIT"
compatibility: "Requires Python 3.12+ (3.14 ContextVar context-manager support noted). Optional pluggy>=1.5 for Tier-3 plugin ports and import-linter (configured in py-quality-gates)."
metadata:
  owner: artagon
  version: "3.0.0"
---

# Python Functional Core & Imperative Shell Architecture

Skill marker: `artagon-python/py-functional-arch/v3`.

Structure Python `3.12`–`3.14+` services and libraries around **Functional Core, Imperative
Shell (FCIS)**: pure total functions and deeply immutable values in `domain/`, narrow
PEP 695 Effect `Protocol` ports in `ports/`, concrete adapters in `shell/`, and an
explicit frozen slotted `AppContext` container — with zero GoF inheritance trees, zero
global mutable singletons, and zero hidden `ContextVar` service locators.

## Reference & Asset Router

Load only the reference matching the active design decision:

| Need | Resource |
| --- | --- |
| PEP 695 Effect `Protocol` composition, structural (non-inheriting) fakes, KISS `MappingProxyType` dispatch, `ContextVar` `try/finally` + `3.14` `with var.set(...)`, lazy Tier-3 `pluggy` ports | [effects, fakes, and plugins](references/effects-fakes-and-plugins.md) |
| FCIS inward layers (`cli\|api -> shell -> ports -> domain` + Tier-0 `shims/`), pure total functions, 6-contract `import-linter` prose, explicit absolute imports, `__all__` facades, `<= 300` LOC splits | [FCIS layers and boundaries](references/fcis-layers-and-boundaries.md) |
| Complete dual-checker (`mypy --strict` + Tier-3 `basedpyright`) reference module | [fcis_core_ports.py](assets/fcis_core_ports.py) |
| Per-skill Python `ast-grep` rule pack (`4` `arch-*` rules) | [ast-grep config](assets/ast-grep/sgconfig.yml) |

Route adjacent concerns to their sole owner in plain text:
- PEP 695 variance rules, phantom type-states, `_MINT_TOKEN` witnesses, and `TypeIs`: `py-type-design`.
- `uv` workspaces, `pyproject.toml` `[project]` packaging, and manifest-only project scaffolding: `py-packaging-uv`.
- `BaseSettings` config loading and the FCIS Composition Root (`bootstrap.py` constructing `AppContext`): `py-config`.
- Canonical `[tool.importlinter]` and `[tool.*]` `pyproject.toml` blocks: `py-quality-gates`.
- Shared Port Contract Suites testing fakes against real adapters: `py-testing`.
- SQLAlchemy 2.0 `DeclarativeBase` ORM adapters and `_to_domain()` repository mappers: `py-persistence`.
- Free-threaded `3.13t`/`3.14t` lock-free scaling benchmarks: `py-performance`.
- Multi-module legacy FCIS extraction workflows: `py-craft-refactor`.

## 1. Functional Core, Imperative Shell (FCIS) & Pure Total Functions

Point every dependency arrow strictly inward toward pure domain logic:

```text
cli/ or api/ (Typer / FastAPI entrypoints consuming AppContext)
   |  depends on
   v
shell/       (HTTP, SQLAlchemy, filesystem, subprocess, pluggy loaders)
   |  depends on
   v
ports/       (PEP 695 Protocol interfaces & pluggy hookspecs — zero I/O)
   |  depends on
   v
domain/      (pure total functions, frozen ADTs/dataclasses — zero I/O)

shims/       (optional Tier-0 <50 ms stdlib-only entrypoints — zero 3rd-party deps)
```

1. **Pure total functions in `domain/`:** Zero network, filesystem, database, clock (`datetime.now`), `os.environ`, `random`, `uuid4`/`uuid7`, or framework imports. Avoid partial crashes (`dict[k]`, `seq[0]`, raw `int(s)`) and never mutate input arguments in place. Deep immutability makes domain logic deterministic and lock-free under free-threaded Python `3.13t`/`3.14t` (`py-performance`).
2. **KISS dispatch tables over OOP factories:** Replace `AbstractFormatterFactory` hierarchies with `Final[Mapping[Key, Callable[...]]]` wrapped in `MappingProxyType`.
3. **SRP constructor arity diagnostic:** A service or handler requiring `7+` collaborators signals mixed responsibilities — split cohesive workflows instead of creating a god-object `ServiceManager`.

```python antipattern rule=arch-no-io-framework-imports-in-domain
from fastapi import HTTPException
```

```python antipattern rule=arch-no-ambient-clock-uuid-in-domain
now = datetime.now(UTC)
```

## 2. PEP 695 Effect `Protocol` Ports, `AppContext` & Structural Fakes

Declare narrow side-effect ports in `ports/`, bundle live handles on one frozen slotted
`AppContext` dataclass (constructed once in `bootstrap.py` via `py-config`), and write
**structural (non-inheriting) fakes** — never subclass a `Protocol` (`class FakeClock(ClockPort):`
defeats structural checking and silently inherits MRO defaults!). Verify conformance via a
typed binding (`clock: ClockPort = FakeClock()`):

```python recipe tier=1 requires=3.12
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Protocol


@dataclass(frozen=True, slots=True, kw_only=True)
class Invoice:
    invoice_id: str
    total_cents: int
    issued_at: datetime


class ClockPort(Protocol):
    def now_utc(self) -> datetime: ...


class InvoiceRepoPort[EntityT, KeyT](Protocol):
    async def get(self, key: KeyT) -> EntityT | None: ...
    async def save(self, entity: EntityT) -> None: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class AppContext:
    """Explicit DI container; never stored in a ContextVar or Pydantic BaseModel."""

    clock: ClockPort
    invoices: InvoiceRepoPort[Invoice, str]


@dataclass(slots=True)
class FakeClock:
    """Structural fake: does NOT inherit from ClockPort."""

    fixed: datetime = datetime(2026, 1, 1, tzinfo=UTC)

    def now_utc(self) -> datetime:
        return self.fixed


@dataclass(slots=True)
class InMemoryInvoiceRepo:
    _rows: dict[str, Invoice] = field(default_factory=dict)

    async def get(self, key: str) -> Invoice | None:
        return self._rows.get(key)

    async def save(self, entity: Invoice) -> None:
        self._rows[entity.invoice_id] = entity

    def snapshot(self) -> MappingProxyType[str, Invoice]:
        return MappingProxyType(dict(self._rows))


def issue_invoice(invoice_id: str, subtotal_cents: int, now: datetime) -> Invoice:
    total = subtotal_cents + (subtotal_cents * 825) // 10_000
    return Invoice(invoice_id=invoice_id, total_cents=total, issued_at=now)


async def create_invoice(
    ctx: AppContext, invoice_id: str, subtotal_cents: int
) -> Invoice:
    invoice = issue_invoice(invoice_id, subtotal_cents, now=ctx.clock.now_utc())
    await ctx.invoices.save(invoice)
    return invoice
```

## 3. `ContextVar` Ambient-Telemetry Discipline & Zero `global` State

- **Ban `global` and hidden service locators:** Never mutate module globals (`arch-no-global-statement`) or stash `AppContext`, DB sessions, or `Settings` inside `ContextVar`.
- **Ambient telemetry only:** Restrict `ContextVar` to cross-cutting correlation metadata (`correlation_id`, `trace_id`). Always pair `token = var.set(val)` with `try / finally: var.reset(token)` inside a `@contextmanager` returning `Generator[T, None, None]` (`3.12+`). On Python `3.14+`, `ContextVar.Token` also works directly as a context manager (`with _CID.set(cid):`).

```python antipattern rule=arch-contextvar-requires-finally-reset
def bad_bind(cid: str) -> object:
    token = _CID.set(cid)
    return token
```

```python antipattern rule=arch-no-global-statement
def bump() -> None:
    global _COUNT
    _COUNT += 1
```

## 4. Six-Contract Boundary Discipline & Enforced `ast-grep` Rules (`4` Rules)

Pair architectural review with mechanical enforcement:
- **6 `import-linter` contracts** (semantics in [FCIS layers and boundaries](references/fcis-layers-and-boundaries.md); canonical `[tool.importlinter]` TOML owned by `py-quality-gates`).
- **4 `arch-*` `ast-grep` rules** (`ast-grep scan --config assets/ast-grep/sgconfig.yml src/`):
  `arch-no-io-framework-imports-in-domain` (`**/domain/**`),
  `arch-no-ambient-clock-uuid-in-domain` (`**/domain/**`),
  `arch-contextvar-requires-finally-reset`, and `arch-no-global-statement`.

## Harmless invocation

Example: `py-functional-arch audit layer boundaries in src/my_pkg/`.

Inspect imports, constructors, `AppContext` wiring, fake definitions, `ContextVar` resets,
and module sizes read-only against the four `arch-*` rules and six FCIS boundary contracts
without editing files. Report `mutations=none`.

## Output contract

Return these items when designing or auditing Python component architecture:
- Layer map (`domain/`, `ports/`, `shell/`, `cli/`|`api/`, optional `shims/`) and inward dependency audit.
- PEP 695 Effect `Protocol` ports, frozen slotted `AppContext`, and structural non-inheriting fakes.
- `ContextVar` ambient-only scope check and lazy `pluggy` seam placement (if Tier 3).
- Verification status (`mypy --strict`, `basedpyright`, `ruff`, `ast-grep`, and `lint-imports` via `py-quality-gates`), marking unrun checks `not checked`.
