# Dual-Channel Envelopes, NDJSON, and SIGPIPE

## Table of Contents

- [1. Dual-Channel Output Contract (Landmine #7)](#1-dual-channel-output-contract-landmine-7)
- [2. Rendering OkEnvelope and ErrEnvelope (JSON & NDJSON)](#2-rendering-okenvelope-and-errenvelope-json--ndjson)
- [3. Rich Tables vs Escaped Stderr Diagnostics](#3-rich-tables-vs-escaped-stderr-diagnostics)
- [4. Non-TTY Interactive Prompt Guards](#4-non-tty-interactive-prompt-guards)
- [5. Single-Boundary Exit Mapping & AppContext via ctx.obj](#5-single-boundary-exit-mapping--appcontext-via-ctxobj)

## 1. Dual-Channel Output Contract (Landmine #7)

Passing JSON through `rich.console.Console().print(json.dumps(...))` or `Console().print_json(...)` breaks downstream consumers (`jq`, `json.loads()`) in non-TTY pipes in two independent ways:

1. **`FORCE_COLOR=1` (even alongside `NO_COLOR=1`):** Rich injects ANSI escape codes (`\x1b[1m`) into `stdout`, raising `json.JSONDecodeError`.
2. **`NO_COLOR=1` or default 80-column non-TTY width:** Rich wraps lines at column 80, inserting literal `\n` bytes inside JSON string values.

Keep machine data, human tables, and operational diagnostics strictly separated:

| Output Surface | `--format text` | `--format json` / `jsonl` | Never Do |
| --- | --- | --- | --- |
| Command payload | `Console(highlight=False)` / `Table` on `stdout` | `sys.stdout.write(json.dumps(..., sort_keys=True) + "\n")` | `Console().print_json(...)` or `print(...)` |
| Expected domain error | `Console(stderr=True, highlight=False)` summary | Rendered `ErrEnvelope` on `stdout` (zero Rich markup) | Dump raw tracebacks or unredacted `ValidationError` |
| Operational logs | `py-observability` stderr `structlog` | `py-observability` stderr `structlog` | `structlog.PrintLoggerFactory()` |

## 2. Rendering `OkEnvelope` and `ErrEnvelope` (JSON & NDJSON)

`OkEnvelope[T]` and `ErrEnvelope` types live in `py-errors` (consuming `RedactedStr` from `py-security`). `py-cli` owns rendering those envelopes to `sys.stdout`—both as pretty-printed deterministic JSON (`indent=2, sort_keys=True`) and as line-delimited streaming NDJSON (`--format jsonl`, `separators=(",", ":"), sort_keys=True`)—while catching `BrokenPipeError` when piped into `head` or `jq -e`:

```python recipe tier=2 requires=3.12
from __future__ import annotations

import contextlib
import json
import os
import signal
import sys
from collections.abc import Iterable, Mapping
from enum import IntEnum, StrEnum
from typing import Protocol, TextIO


class OutputFormat(StrEnum):
    TEXT = "text"
    JSON = "json"
    JSONL = "jsonl"


class ExitCode(IntEnum):
    OK = 0
    VALIDATION = 2
    UNAVAILABLE = 69
    SIGPIPE = 128 + int(getattr(signal, "SIGPIPE", 13))


class DumpableEnvelope(Protocol):
    def model_dump(self, *, mode: str = "json") -> dict[str, object]: ...


def _silence_broken_stdout(out: TextIO) -> None:
    devnull_fd = os.open(os.devnull, os.O_WRONLY)
    try:
        with contextlib.suppress(OSError):
            _ = os.dup2(devnull_fd, out.fileno())
    finally:
        os.close(devnull_fd)


def render_envelope(envelope: DumpableEnvelope, *, compact: bool = False) -> ExitCode:
    """Serialize a validated OkEnvelope or ErrEnvelope directly to sys.stdout."""
    payload = envelope.model_dump(mode="json")
    if compact:
        encoded = json.dumps(payload, separators=(",", ":"), sort_keys=True) + "\n"
    else:
        encoded = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    out: TextIO = sys.stdout
    try:
        _ = out.write(encoded)
        out.flush()
    except BrokenPipeError:
        _silence_broken_stdout(out)
        return ExitCode.SIGPIPE
    return ExitCode.OK


def stream_ndjson_records(records: Iterable[Mapping[str, object]]) -> ExitCode:
    """Emit streaming --format jsonl records, halting cleanly on SIGPIPE (exit 141)."""
    out: TextIO = sys.stdout
    try:
        for record in records:
            line = (
                json.dumps(dict(record), separators=(",", ":"), sort_keys=True) + "\n"
            )
            _ = out.write(line)
            out.flush()
    except BrokenPipeError:
        _silence_broken_stdout(out)
        return ExitCode.SIGPIPE
    return ExitCode.OK
```

Redirecting file descriptor `1` onto `os.devnull` before returning `141` prevents CPython's interpreter shutdown flush from writing `Exception ignored in: <_io.TextIOWrapper name='<stdout>'>` onto `stderr`.

## 3. Rich Tables vs Escaped `stderr` Diagnostics

Import `rich.console.Console`, `rich.markup.escape`, and `rich.table.Table` inside text-mode helpers so `--format json` and root `--help` never pay Rich's import latency. Always construct `Console(..., highlight=False)` so Rich's regex highlighter does not inject unpredictable ANSI spans into UUIDs, numbers, or paths, and escape untrusted strings so filenames like `dir[/x]/spec.yaml` never raise `rich.errors.MarkupError`:

```python recipe tier=1 requires=3.12
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True, slots=True, kw_only=True)
class TargetSummaryRow:
    target: str
    status: str
    artifact_count: int


def render_summary_table(title: str, rows: Sequence[TargetSummaryRow]) -> None:
    from rich.console import Console
    from rich.markup import escape
    from rich.table import Table

    console = Console(highlight=False)
    table = Table(title=escape(title))
    table.add_column("Target")
    table.add_column("Status")
    table.add_column("Artifacts", justify="right")
    for row in rows:
        table.add_row(escape(row.target), escape(row.status), str(row.artifact_count))
    console.print(table)


def render_stderr_diagnostic(
    command: str, reason_code: str, safe_message: str, code: int
) -> None:
    from rich.console import Console
    from rich.markup import escape

    err_console = Console(stderr=True, highlight=False)
    err_console.print(
        f"[red]\\[FAILED (exit {code})][/red] "
        f"command={escape(command)} reason={escape(reason_code)}"
    )
    err_console.print(safe_message, markup=False, soft_wrap=True)
```

## 4. Non-TTY Interactive Prompt Guards

Never attach `prompt=True` to `typer.Option(...)` or call bare `typer.confirm()`, `typer.prompt()`, or `rich.prompt.Prompt.ask()`. In CI runners, git hooks, and AI agent harnesses, `stdin` is closed or `/dev/null`, causing unguarded prompts to hang or crash with `click.exceptions.Abort`. Always pair destructive actions with `--yes` and an explicit `sys.stdin.isatty()` guard:

```python recipe tier=2 requires=3.12
from __future__ import annotations

import sys
from typing import Annotated

import typer


def confirm_or_fail_closed(*, assume_yes: bool, question: str) -> None:
    if assume_yes:
        return
    if not sys.stdin.isatty():
        _ = sys.stderr.write(
            "ERROR [non_interactive_tty]: pass --yes in non-TTY environments\n"
        )
        sys.stderr.flush()
        raise typer.Exit(code=2)
    if not typer.confirm(question):
        raise typer.Exit(code=1)


def cmd_prune_cache(
    yes: Annotated[
        bool, typer.Option("--yes", "-y", help="Confirm non-interactively.")
    ] = False,
) -> None:
    confirm_or_fail_closed(assume_yes=yes, question="Remove stale cache entries?")
```

```python antipattern rule=cli-no-unguarded-interactive-prompt
def bad_clean(target: Annotated[str, typer.Option(prompt=True)]) -> None:  # BAD: blocks non-TTY
    del target
```

## 5. Single-Boundary Exit Mapping & `AppContext` via `ctx.obj`

1. **Normative exit codes:** Keep one `ExitCode(IntEnum)` table (`0` OK, `1` drift/audit failure, `2` validation/usage, `3` policy, `4` path safety, `69` POSIX `EX_UNAVAILABLE` for missing optional extras, `141` `SIGPIPE`). Never call `sys.exit()` or `raise typer.Exit(...)` inside `domain/` or `ports/`.
2. **Safe boundary projection:** When catching Pydantic `ValidationError` at a CLI boundary, project safe field locations through `public_validation_errors` from `py-errors`—never serialize raw `exc.errors()` or `exc.json()`.
3. **`ctx.obj` injection:** Populate `ctx.obj` in `@app.callback()` via `py-config`'s `bootstrap_cli()` only when `not isinstance(ctx.obj, AppContext)` so `CliRunner().invoke(app, [...], obj=fake_ctx)` injects structural fake ports without monkeypatching module globals.
