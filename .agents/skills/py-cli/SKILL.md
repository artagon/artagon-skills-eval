---
name: py-cli
description: "Builds thin Python Typer, Rich, and Tier-0 stdlib argparse CLI shells with dual-channel JSON or NDJSON stdout and stderr Console diagnostics. Use when authoring subcommands, LazyTyperGroup, HotPathShimDescriptor, typer.Context.obj, main(argv), BrokenPipeError or typer.Exit codes, markup=False, or Click CliRunner tests. Do not use for error envelope types or DomainError algebra (py-errors) or structlog stderr pipelines (py-observability)."
license: Apache-2.0 AND MIT
compatibility: Requires Python 3.12+, Typer 0.15+ (Click 8.2+), and Rich 13.9+ for Tier 1-3 CLIs; Tier-0 hot-path shims use Python stdlib argparse only.
metadata:
  owner: artagon
  version: "3.0.0"
---

# Python Dual-Channel CLI Imperative Shells

Skill marker: `artagon-python/py-cli/v3`.

Build thin Python `3.12+` CLI imperative shells that keep domain pipelines pure, render deterministic JSON and NDJSON directly to `sys.stdout`, isolate human diagnostics on `sys.stderr`, and hold `--help` / `--version` cold starts under `100 ms` (`<50 ms` on Tier-0 stdlib shims).

## Choose the CLI Tier and Resource

| Tier | Target Surface | CLI Imperative Shell Contract |
| --- | --- | --- |
| **Tier 0** | `<50 ms` hook or wire shims (`python3 -I -S -B`), zero-dep CLIs | Pure stdlib `argparse` + frozen slotted `HotPathShimDescriptor` (zero `msgspec`), `IntEnum` exit codes, raw `json.dumps` / NDJSON `stdout` with `BrokenPipeError` (`141`), `stderr` diagnostics, `main(argv: Sequence[str] \| None) -> int`. Non-CLI stdlib libraries omit `argparse`. |
| **Tier 1** | Standard CLIs and compilers (`typer`, `rich`, `pydantic`) | `typer.Typer(add_completion=False, no_args_is_help=True)`, `Annotated` params, `StrEnum` `OutputFormat`, Rich text + raw JSON `stdout`, `Console(stderr=True, highlight=False)`, single-boundary `typer.Exit`, `main(argv) -> int`. |
| **Tier 2** | Functional-core / imperative-shell CLIs | Tier 1 + pre-wired `AppContext` via `ctx.obj`, rendering `OkEnvelope[T]` / `ErrEnvelope` on `stdout`, non-TTY `sys.stdin.isatty()` prompt guards. |
| **Tier 3** | Multi-group workspaces and plugin CLIs | Tier 2 + `click`-typed `LazyTyperGroup` (`<100 ms` `--help`), fail-closed `EX_UNAVAILABLE = 69` on missing optional extras, parametrized lazy `--help` and import-isolation tests. |

Load only the resource matching the active task:

| Need | Resource |
| --- | --- |
| Landmine #7 Rich JSON corruption, `OkEnvelope[T]` / `ErrEnvelope` JSON & NDJSON rendering, `BrokenPipeError` (`141`), non-TTY guards, single-boundary `ExitCode` (`69`), and `ctx.obj` `AppContext` | [Dual-Channel Envelopes, NDJSON, and SIGPIPE](references/dual-channel-and-envelopes.md) |
| Zero-`Any` `click`-typed `LazyTyperGroup` (`@root_app.callback()`), Tier-0 `<50 ms` stdlib `argparse` + `HotPathShimDescriptor`, and Click `8.2+` `CliRunner()` 5-test suite | [Lazy Startup, Tier-0 Shims, and CliRunner Testing](references/lazy-startup-shims-clirunner.md) |
| Complete dual-checker verified Tier-0 stdlib shim and `HotPathShimDescriptor` module | [Tier-0 Stdlib Shim Module](assets/tier0_shim.py) |
| Executable per-skill `ast-grep` rule pack (`cli-*`) | [CLI ast-grep Config](assets/ast-grep/sgconfig.yml) |

Sibling single-owner boundaries (plain-text skill names):
- `OkEnvelope[T]`, `ErrEnvelope`, `DomainError` hierarchies, and `public_validation_errors` belong to `py-errors` (`RedactedStr` belongs to `py-security`).
- `AppContext` port-container design belongs to `py-functional-arch`; `bootstrap.py` startup construction belongs to `py-config`.
- `structlog` stderr processor pipelines and `ProcessorFormatter` belong to `py-observability`; `-X importtime` latency tables belong to `py-performance`.

## Canonical Thin Typer + Rich Shell

Keep domain modules free of `typer`, `rich`, `sys.exit`, and `print`. Receive `AppContext` through `ctx.obj`, render envelopes via pipe-safe `sys.stdout.write`, guard interactive confirmations with `--yes` + `sys.stdin.isatty()`, and expose `main(argv: Sequence[str] | None = None) -> int`:

```python recipe tier=2 requires=3.12
from __future__ import annotations

import contextlib
import json
import os
import signal
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import IntEnum, StrEnum
from pathlib import Path
from typing import Annotated, Protocol, TextIO

import typer

__version__ = "3.0.0"


class OutputFormat(StrEnum):
    TEXT = "text"
    JSON = "json"
    JSONL = "jsonl"


class ExitCode(IntEnum):
    OK = 0
    DRIFT = 1
    VALIDATION = 2
    POLICY = 3
    PATH_SAFETY = 4
    UNAVAILABLE = 69
    SIGPIPE = 128 + int(getattr(signal, "SIGPIPE", 13))


class SpecOutcomePort(Protocol):
    def to_envelope_dict(self, command: str) -> dict[str, object]: ...


class CliBoundaryError(Protocol):
    @property
    def exit_code(self) -> ExitCode: ...
    @property
    def reason_code(self) -> str: ...
    def to_err_envelope_dict(self, command: str) -> dict[str, object]: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class CliAppContext:
    output_format: OutputFormat = OutputFormat.TEXT
    work_dir: Path = Path()


def write_stdout_line(text: str) -> None:
    out: TextIO = sys.stdout
    try:
        _ = out.write(text)
        out.flush()
    except BrokenPipeError:
        devnull = os.open(os.devnull, os.O_WRONLY)
        try:
            with contextlib.suppress(OSError):
                _ = os.dup2(devnull, out.fileno())
        finally:
            os.close(devnull)
        raise typer.Exit(code=int(ExitCode.SIGPIPE)) from None


def emit_json_payload(payload: Mapping[str, object], fmt: OutputFormat) -> None:
    if fmt is OutputFormat.JSONL:
        raw = json.dumps(dict(payload), separators=(",", ":"), sort_keys=True) + "\n"
    else:
        raw = json.dumps(dict(payload), indent=2, sort_keys=True) + "\n"
    write_stdout_line(raw)


def emit_cli_failure(
    fmt: OutputFormat, command: str, err: CliBoundaryError, detail: str
) -> None:
    if fmt in (OutputFormat.JSON, OutputFormat.JSONL):
        emit_json_payload(err.to_err_envelope_dict(command), fmt)
        return
    from rich.console import Console
    from rich.markup import escape

    err_console = Console(stderr=True, highlight=False)
    err_console.print(
        f"[red]\\[FAILED (exit {int(err.exit_code)})][/red] "
        f"command={escape(command)} reason={escape(err.reason_code)}"
    )
    err_console.print(detail, markup=False, soft_wrap=True)


def require_confirmation(*, assume_yes: bool, prompt_text: str) -> None:
    if assume_yes:
        return
    if not sys.stdin.isatty():
        raise typer.Exit(code=int(ExitCode.VALIDATION))
    if not typer.confirm(prompt_text):
        raise typer.Exit(code=int(ExitCode.DRIFT))


def require_app_context(ctx: typer.Context) -> CliAppContext:
    if isinstance(ctx.obj, CliAppContext):
        return ctx.obj
    raise RuntimeError("CliAppContext missing on typer.Context.obj")


def _version_callback(show_version: bool) -> None:
    if show_version:
        write_stdout_line(f"mytool {__version__}\n")
        raise typer.Exit(code=int(ExitCode.OK))


app = typer.Typer(
    name="mytool",
    help="Thin dual-channel Typer + Rich CLI shell.",
    add_completion=False,
    no_args_is_help=True,
)


@app.callback()
def root_callback(
    ctx: typer.Context,
    output_format: Annotated[
        OutputFormat,
        typer.Option("--format", "-f", help="Output format: text, json, or jsonl."),
    ] = OutputFormat.TEXT,
    work_dir: Annotated[
        Path,
        typer.Option("--work-dir", "-C", help="Base working directory."),
    ] = Path(),
    version: Annotated[
        bool,
        typer.Option("--version", "-V", callback=_version_callback, is_eager=True),
    ] = False,
) -> None:
    del version
    if not isinstance(ctx.obj, CliAppContext):
        ctx.obj = CliAppContext(output_format=output_format, work_dir=work_dir)


@app.command("check")
def cmd_check(
    ctx: typer.Context,
    spec: Annotated[Path, typer.Argument(help="Spec path relative to --work-dir.")],
) -> None:
    app_ctx = require_app_context(ctx)
    resolved = spec if spec.is_absolute() else app_ctx.work_dir / spec
    if not resolved.is_file():
        err_doc = {
            "command": "check",
            "error": "Spec file does not exist",
            "exit_code": int(ExitCode.VALIDATION),
            "ok": False,
            "reason_code": "spec_not_found",
        }
        if app_ctx.output_format in (OutputFormat.JSON, OutputFormat.JSONL):
            emit_json_payload(err_doc, app_ctx.output_format)
        else:
            from rich.console import Console

            Console(stderr=True, highlight=False).print(
                f"ERROR [spec_not_found]: {resolved}", markup=False, soft_wrap=True
            )
        raise typer.Exit(code=int(ExitCode.VALIDATION))

    ok_doc = {
        "command": "check",
        "data": {"spec": str(resolved)},
        "exit_code": 0,
        "ok": True,
    }
    if app_ctx.output_format in (OutputFormat.JSON, OutputFormat.JSONL):
        emit_json_payload(ok_doc, app_ctx.output_format)
        return
    from rich.console import Console
    from rich.markup import escape

    Console(highlight=False).print(
        f"[green]\\[OK][/green] checked {escape(str(resolved))}"
    )


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        app(args=args, prog_name="mytool", standalone_mode=True)
        return int(ExitCode.OK)
    except SystemExit as exc:
        if exc.code is None:
            return int(ExitCode.OK)
        return int(exc.code) if isinstance(exc.code, int) else int(ExitCode.VALIDATION)
```

## Non-Negotiable Rules & `ast-grep` Enforcement

Run `ast-grep scan --config plugins/artagon-python/skills/py-cli/assets/ast-grep/sgconfig.yml` to enforce all three structural CLI contracts:

1. **Always disable shell completion (`cli-typer-require-no-completion`):** Every `typer.Typer(...)` must pass `add_completion=False` (and `no_args_is_help=True` on root apps).
2. **Never route JSON through Rich or bare `print()` (`cli-no-rich-json-or-bare-print`):** Rich `Console().print(json.dumps(...))` and `print_json(...)` inject ANSI escapes under `FORCE_COLOR=1` and hard-wrap strings at 80 columns under `NO_COLOR=1`.
3. **Never call unguarded interactive prompts (`cli-no-unguarded-interactive-prompt`):** Require `--yes` / `--non-interactive` flags and a preceding `sys.stdin.isatty()` check before `typer.confirm` / `typer.prompt` / `Prompt.ask`, and never set `typer.Option(prompt=True)`.
4. **Never pass `mix_stderr` to `CliRunner()`:** Click `8.2+` removed `mix_stderr` (`TypeError`); `CliRunner()` separates `result.stdout` and `result.stderr` natively.

```python antipattern rule=cli-no-rich-json-or-bare-print
# BAD: Rich wraps JSON at 80 columns and injects ANSI codes under FORCE_COLOR=1
Console().print(envelope.model_dump_json(indent=2))
```

## Harmless invocation

Example: `py-cli check src/my_pkg/cli.py`.

Scan the target CLI module read-only with `assets/ast-grep/sgconfig.yml` and inspect for Rich JSON stdout writes, missing `add_completion=False`, unguarded prompts, eager heavy imports, or removed `mix_stderr` test kwargs. Report `mutations=none`.

## Output contract

Return these items:
- Files created or modified and the selected CLI tier (`0`, `1`, `2`, or `3`).
- Dual-channel proof: raw `sys.stdout.write` JSON/NDJSON + `BrokenPipeError` (`141`) handling, and `Console(stderr=True, highlight=False)` with `markup=False` / `escape()`.
- Exit-code mapping at the single CLI boundary (including `EX_UNAVAILABLE = 69` where applicable) and `main(argv: Sequence[str] | None) -> int`.
- Verification results (`CliRunner()` pipe/help/isolation suite, `ast-grep`, `ruff`, `mypy --strict`, `basedpyright`).
