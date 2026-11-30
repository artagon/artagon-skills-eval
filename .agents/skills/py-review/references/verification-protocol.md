# Review Verification Protocol & Severity Calibration

Sole canonical owner of the 4-Gate Review Verification Protocol for `artagon-python` `v3.0.0`. Every candidate finding—whether from manual reading, static gates, or Stage 2 `ast-grep` rule packs—must pass every applicable gate below before appearing in a review verdict.

## 1. Four Hard Evidence Gates (Execute in Order)

Complete these four gates sequentially for every candidate finding. If any gate fails, **drop the finding** or reframe it as a bounded verification question rather than an assertion.

1. **Gate 1 — Full enclosing unit read:** Read and cite the entire enclosing function, method, or class (`file:start-end` or symbol name), never diff-hunk context alone.
2. **Gate 2 — Workspace reference check (mandatory for "unused", "dead code", "orphaned export", or "never called"):** Search across `src/`, `tests/`, and `pyproject.toml` using `ripwire` (when installed) or `rg` / `git grep`, and confirm `__all__`, `[project.scripts]`, `[project.entry-points]`, `pluggy` `@hookimpl`, Pydantic `@field_validator`/`@model_validator`, and `pytest` fixtures.
3. **Gate 3 — Boundary and lifecycle check (mandatory for "missing validation", "missing error handling", "resource leak", or "race condition"):** Inspect callers, FastAPI `Depends` and exception handlers, Pydantic boundary models, context managers (`with` / `async with` / `ExitStack` / `AsyncExitStack`), and `asyncio.TaskGroup` / `asyncio.timeout` scopes to confirm another layer does not already enforce the guarantee.
4. **Gate 4 — Exact evidence anchor:** Attach `[FILE:LINE]` pointing to the exact offending statement (1-indexed).

## 2. Normative `ast-grep` to Review Severity Map

`scripts/run_rule_packs.py` maps Stage 2 `ast-grep` findings to initial review severities using this table. Every mapped hit must still pass Gates 1–4 (for example, confirming a flagged line is reachable production code and not an intentional boundary adapter):

| `ast-grep` Severity | Rule Prefix / Scope | Initial Review Severity | Blocks `Verdict`? |
| --- | --- | --- | --- |
| `error` | `sec-*` (injection, unsafe exec/deser, insecure temp/hash, secret literal violation) | **Critical** | Yes |
| `error` | All other rule packs (`adts-*`, `types-*`, `arch-*`, `err-*`, `cli-*`, `cfg-*`, `obs-*`, `conc-*`, `jobs-*`, `perf-*`, `fastapi-*`, `db-*`, `test-*`, `pkg-*`, `gate-*`, `craft-*`, `rev-*`) | **Major** | Yes (upgrade to `Critical` if exploitable or guaranteed happy-path data corruption) |
| `warning` | Advisory / migration rules (e.g., `craft-no-legacy-optional-or-union`, `test-hypothesis-soundness` `from_type`) | **Minor** | No |
| `info` / `hint` | Informational structural hints | **Informational** | No |

## 3. Pre-Report Verification Checklist

- [ ] Read the full enclosing function or class, not only the `+` lines in the hunk.
- [ ] Checked `pyproject.toml` (`ruff`, `mypy`, `basedpyright`, `import-linter`) so configured passing checks are never contradicted manually.
- [ ] Verified workspace callers, `__all__`, entry points, and framework decorators before claiming dead code.
- [ ] Checked inline rationale comments (`# NOTE:`, `# Intentional:`) and repository `AGENTS.md` / `CLAUDE.md` contracts.
- [ ] Confirmed current Python `3.12`–`3.14+`, Pydantic v2, FastAPI `0.115+`, and SQLAlchemy 2.0 semantics before flagging an idiom.
- [ ] Recorded `rule packs executed: N/18` and any missing packs or uninstalled Stage 4 domain lenses honestly.

## 4. Category Verification Rules

### 4.1 Unused Symbol or Export

Before flagging any symbol as unused:
1. Run `ripwire . --uses=<symbol>` (or `rg -n '\b<symbol>\b' src tests pyproject.toml` / `git grep`).
2. Inspect package `__init__.py` `__all__` facades.
3. Inspect dynamic discovery surfaces (`pytest_*` hooks, `@pytest.fixture`, Pydantic validators, `pluggy` hooks, SQLAlchemy `Mapped` attributes, Typer commands, FastAPI routers).

### 4.2 Missing Validation or Error Handling

Before flagging missing checks inside an inner helper:
1. Check whether an upstream Pydantic `BaseModel`, `TypeAdapter`, or FastAPI `Query`/`Header`/`Body` parameter already parsed and constrained the input at the system edge.
2. Check whether a central FastAPI `@app.exception_handler` or single CLI boundary (`typer.Exit`) translates `DomainError` uniformly.

### 4.3 Type Narrowing vs Unsafe Cast

Do not confuse a variable annotation or sound `TypeIs` guard with an unchecked runtime cast:

```python recipe tier=1 requires=3.12
from __future__ import annotations

from dataclasses import dataclass

from typing_extensions import TypeIs


@dataclass(frozen=True, slots=True, kw_only=True)
class ActiveAccount:
    account_id: str


def is_active_account(value: object) -> TypeIs[ActiveAccount]:
    """Narrow value soundly across both if and else branches."""
    return isinstance(value, ActiveAccount)


def extract_account_id(raw: object) -> str | None:
    """Use a variable annotation plus TypeIs narrowing without an unsafe cast."""
    candidate: object | None = raw
    if is_active_account(candidate):
        return candidate.account_id
    return None
```

### 4.4 Resource Leaks & Cancellation Races

Before flagging a leak or cancellation hazard:
1. Check whether an enclosing `with` / `async with`, FastAPI `yield` dependency (`try` / `finally`), or `ExitStack` / `AsyncExitStack` owns cleanup.
2. Check whether `asyncio.TaskGroup` or `asyncio.timeout` cancels sibling tasks and re-raises `asyncio.CancelledError` cleanly.

### 4.5 Performance Claims

Flag performance defects **only** on hot paths (request loops, unbounded N+1 SQL queries, blocking calls on the asyncio event loop, quadratic string concatenation in loops, or top-level imports blowing `<100 ms` CLI `--help`). Do not flag cold one-shot setup code or `< 100`-element tuples.

## 5. Valid Patterns (Do NOT Flag as Defects)

| Pattern in Diff | Why It Is Valid (False-Positive Exemption) |
| --- | --- |
| `Optional[T]` or `Union[A, B]` in existing modules | Advisory only (`Minor` via `craft-no-legacy-optional-or-union`); never flag as blocking unless project Ruff `UP007`/`UP045` is configured and failing, and never suggest blind `"Node" \| None` rewrites |
| `typing.cast()` after an explicit runtime guard or inside `TypeIs` | Standard static bridge (e.g., `cast(list[object], xs)` inside `TypeIs`) for `mypy` and `basedpyright` |
| `dict.get(key, default)` | Idiomatic optional key lookup, not silent error suppression |
| Local variable annotation (`x: Item = ...`) | Static type hint, not an unchecked runtime cast |
| Scoped `# noqa: <CODE>` with explicit rationale | Valid targeted exemption (flag only blanket `# noqa` or `# type: ignore` / `# pyright: ignore` in `src/`) |
| FastAPI `Depends()` without redundant manual body checks | FastAPI and Pydantic validate declared dependency and body parameters before route entry |
| `async def` route with pure in-memory logic and no `await` | Valid non-blocking handler signature |
| Separate Pydantic DTO vs SQLAlchemy `DeclarativeBase` model | Intentional FCIS adapter seam preventing ORM leakage into `domain/` |
| `assert` without custom message in `tests/` or default function-scope `@pytest.fixture` | `pytest` rewrites test assertions for rich diffs and isolates function-scoped fixtures by default |
| Structural `Protocol` fakes or `monkeypatch` instead of `unittest.mock` | Preferred deterministic test isolation |

## 6. Severity Calibration, Diff Confinement & Re-Review Convergence

- **Critical (Blocking):** Exploitable security vulnerabilities (SQL/command injection, path traversal, secret leaks), data corruption, guaranteed happy-path crashes, or breaking public API/wire regressions.
- **Major (Blocking):** Incorrect business logic, blocking I/O inside `async def`, unbounded N+1 queries, leaked DB connections/transactions, swallowed `BaseException`/`CancelledError`, or invariant-bypassing `model_copy(update=...)`.
- **Minor (Non-Blocking):** Local readability, advisory upgrade warnings, docstring gaps, or a single consolidated missing-test-coverage note (`"Missing test coverage for X, Y"`).
- **Informational (Non-Blocking — excluded from `Verdict`):** Any suggestion requiring **net-new code or dependencies that did not exist before the diff** (new third-party libraries, new subpackages, new `Protocol` layers, or refactors outside diff scope).
- **Diff Confinement:** Review only changed files and their direct caller/contract seams unless the user explicitly passed `--full`.
- **Do Not Flag:** Style preferences already passing `ruff`, generated schema/protobuf artifacts, or hypothetical failures requiring impossible preconditions.
- **Re-Review Convergence:** On follow-up reviews after fixes, verify **only** previously reported items and regressions inside the fix hunks; never open fresh discovery findings on untouched lines.
