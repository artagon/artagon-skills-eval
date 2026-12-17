---
trigger: glob
globs: "**/*.py, *.py"
description: "Generic Python rules for FCIS layer isolation, Protocol Effect ports, zero silent failures, Typer+Rich dual-channel CLI shells, and complexity budgets."
---

# Python Rule: FCIS Architecture, Zero Silent Failures, and CLI Shell

Apply to all Python source modules and CLI entrypoints.

## Functional Core / Imperative Shell (FCIS)

- Keep `domain/` pure: zero filesystem, CLI, database, network, clock, randomness, or subprocess imports, and zero import-time disk reads.
- Isolate all side effects and pluggable integrations behind structural `Protocol` ports (using PEP 695 generics when parameterized). Satisfy ports structurally in concrete adapters and deterministic in-memory test fakes without inheritance coupling.
- Use `@dataclass(frozen=True, slots=True)` for non-serialized runtime wiring envelopes (such as `AppContext`) and inject per-invocation state through CLI context (`ctx.obj`) or explicit function parameters.
- Ban mutable module-level `dict`, `list`, or `set` globals and singletons; use `Final` immutable tuples, frozensets, or `MappingProxyType` for read-only module constants.
- Ban `sys.path.insert`, `sys.path.append`, and `sys.meta_path` mutation.

## Zero Silent Failures

- Pure `domain/` logic and typed Effect `Protocol` ports MUST return typed `Result[T, E]` values; never raise untyped exceptions across layer boundaries.
- Catch stdlib or third-party exceptions at thin `shell/` or adapter boundaries and map them immediately to a closed domain error ADT.
- Never ignore a `Result` return value (enforced by strict unused-call-result checks).
- Ban bare or empty `except: pass` blocks and `contextlib.suppress(Exception)` / `suppress(BaseException)`.
- Never swallow subprocess `stdout` or `stderr`.
- Never call `sys.exit()` inside `domain/` or `shell/`.

## Thin Typer + Rich CLI Shell

- Construct CLI apps with `typer.Typer(name=..., help=..., add_completion=False, no_args_is_help=True)` and inject `AppContext` via `typer.Context.obj`.
- Declare CLI parameters with `Annotated[T, typer.Argument(...)]` and `Annotated[T, typer.Option(...)]`.
- Enforce strict dual-channel output (`OutputFormat = Literal["json", "text"]`):
  - **`json` mode:** Bypass Rich completely and write deterministic JSON directly to `sys.stdout` (never mix ANSI escape codes or soft line wrapping into JSON output).
  - **`text` mode:** Use Rich `Console` / `Table` for human-readable `stdout` output and route diagnostics to `stderr`.
- Centralize error termination in a single CLI-boundary emitter that:
  1. Logs scrubbed structured diagnostics (`reason_code`, `exit_code`, `error`, `log_paths`) to `stderr` via `structlog` so `stdout >/dev/null` never hides failures.
  2. Writes the typed error envelope to `stdout` in JSON mode.
  3. Maps the closed error ADT 1-to-1 onto normative exit codes via exhaustive `match`/`assert_never` and exits via `raise typer.Exit(code=code)`.

## Formatting and Complexity Budgets

- Format with `line-length = 100`.
- Keep modules concise (target `<= 300` LOC per module).
- Keep McCabe cyclomatic complexity `CC <= 8` (hard CI cap `<= 10`; zero Grade-C or worse functions under `radon cc -n C`).
