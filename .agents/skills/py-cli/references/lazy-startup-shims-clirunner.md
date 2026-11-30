# Lazy Startup, Tier-0 Shims, and CliRunner Testing

## Table of Contents

- [1. Sub-100ms Cold-Start Contract & Zero-Any LazyTyperGroup](#1-sub-100ms-cold-start-contract--zero-any-lazytypergroup)
- [2. Tier-0 Sub-50ms Stdlib argparse & HotPathShimDescriptor](#2-tier-0-sub-50ms-stdlib-argparse--hotpathshimdescriptor)
- [3. Click 8.2+ CliRunner Five-Part Verification Suite](#3-click-82-clirunner-five-part-verification-suite)

## 1. Sub-100ms Cold-Start Contract & Zero-`Any` `LazyTyperGroup`

Root `mytool --help` and `mytool --version` must complete in `<100 ms` (`py-performance` owns the full `-X importtime` benchmark matrix showing eager `typer + rich + pydantic + pydantic-settings` exceeds `200 ms`). Restrict top-level imports in root `cli.py` to Python stdlib plus `typer` / `click`.

For multi-group CLIs, subclass `typer.core.TyperGroup` using explicit `click.Context` and `click.HelpFormatter` annotations (zero `Any`, zero extra import overhead because `typer` already loads `click`). Override `format_commands` with `rich_markup_mode=None` so root `--help` prints short descriptions without eagerly importing lazy submodules, and always attach `@root_app.callback()`:

```python recipe tier=3 requires=3.12
from __future__ import annotations

import importlib
from collections.abc import Mapping
from typing import ClassVar, override

import click
import typer
from typer.core import TyperCommand, TyperGroup


class LazyTyperGroup(TyperGroup):
    """Click-typed lazy command group preserving <100ms root --help latency."""

    lazy_subcommands: ClassVar[Mapping[str, tuple[str, str]]] = {
        "compile": (
            "my_pkg.cli_compile:compile_app",
            "Compile specs into target bundles.",
        ),
        "verify": (
            "my_pkg.cli_verify:verify_app",
            "Verify artifact digests and schemas.",
        ),
    }

    @override
    def list_commands(self, ctx: click.Context) -> list[str]:
        eager = super().list_commands(ctx)
        return sorted(set(eager) | set(self.lazy_subcommands))

    @override
    def get_command(self, ctx: click.Context, cmd_name: str) -> click.Command | None:
        if cmd_name in self.lazy_subcommands:
            import_path, _short_help = self.lazy_subcommands[cmd_name]
            return self._resolve_lazy_target(cmd_name, import_path)
        return super().get_command(ctx, cmd_name)

    @override
    def format_commands(
        self, ctx: click.Context, formatter: click.HelpFormatter
    ) -> None:
        rows: list[tuple[str, str]] = []
        for name in self.list_commands(ctx):
            if name in self.lazy_subcommands:
                rows.append((name, self.lazy_subcommands[name][1]))
                continue
            cmd = super().get_command(ctx, name)
            if cmd is not None and not cmd.hidden:
                rows.append((name, cmd.get_short_help_str(limit=formatter.width)))
        if rows:
            with formatter.section("Commands"):
                formatter.write_dl(rows)

    def _resolve_lazy_target(self, cmd_name: str, import_path: str) -> click.Command:
        module_name, attr_name = import_path.split(":", maxsplit=1)
        module = importlib.import_module(module_name)
        target: object = getattr(module, attr_name)
        if isinstance(target, typer.Typer):
            command = typer.main.get_command(target)
            command.name = cmd_name
            return command
        if isinstance(target, (TyperCommand, TyperGroup, click.Command)):
            target.name = cmd_name
            return target
        msg = f"Lazy subcommand {import_path!r} must resolve to Typer or click.Command"
        raise TypeError(msg)


root_app = typer.Typer(
    name="mytool",
    help="Multi-group CLI with lazy subcommand loading.",
    cls=LazyTyperGroup,
    rich_markup_mode=None,
    add_completion=False,
    no_args_is_help=True,
)


@root_app.callback()
def _root_callback() -> None:
    """Required on pure-lazy root apps so Typer 0.15+ constructs a Click Group."""
```

```python antipattern rule=cli-typer-require-no-completion
bad_app = typer.Typer(name="mytool")  # BAD: omits add_completion=False
```

## 2. Tier-0 Sub-50ms Stdlib `argparse` & `HotPathShimDescriptor`

Subprocess hot-path shims invoked via `python3 -I -S -B` must start in `<50 ms` with **zero third-party dependencies** (do **not** import `typer`, `rich`, `pydantic`, or `msgspec`). Use `argparse` paired with a `@dataclass(frozen=True, slots=True, kw_only=True)` `HotPathShimDescriptor` that hides credential paths and HMAC digests from `repr()` via `field(repr=False)` and freezes environment maps with `MappingProxyType`. The complete dual-checker verified module ships in `assets/tier0_shim.py`:

```python fragment requires=3.12
@dataclass(frozen=True, slots=True, kw_only=True)
class HotPathShimDescriptor:
    schema_version: str
    trial_id: str
    real_binary: str
    hmac_digest_hex: str = field(repr=False)
    credential_env_path: str | None = field(default=None, repr=False)
    injected_env: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
```

## 3. Click `8.2+` `CliRunner()` Five-Part Verification Suite

Click `8.2+` removed the `mix_stderr` parameter—never call `CliRunner(mix_stderr=False)` (`TypeError`). Instantiate `CliRunner()` directly: `result.stdout` and `result.stderr` are separated by default, while `result.output` contains the combined stream.

Every CLI test suite should verify five contracts:
1. **Pipe safety under `FORCE_COLOR=1`, `NO_COLOR=1`, and `COLUMNS=80`:** `json.loads(result.stdout)` succeeds with zero `\x1b[` escapes and empty `result.stderr`.
2. **Parametrized `--help` smoke test** across root and every lazy subcommand (`["--help"]`, `["compile", "--help"]`, `["verify", "--help"]`).
3. **Import-isolation subprocess check** confirming `pydantic` and `pydantic_settings` remain unloaded on `import my_pkg.cli`.
4. **`ctx.obj` fake injection + normative exit codes** (`ExitCode.VALIDATION = 2`, `ExitCode.UNAVAILABLE = 69`, and bracketed path `[/x]` markup escaping).
5. **`main(argv: Sequence[str] | None) -> int` + `BrokenPipeError` (`141`)** verification:

```python recipe tier=2 requires=3.12
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

runner = CliRunner()


def run_color_pipe_check(
    app: typer.Typer, spec_path: Path, env_vars: dict[str, str]
) -> None:
    result = runner.invoke(
        app, ["--format", "json", "check", str(spec_path)], env=env_vars
    )
    assert result.exit_code == 0
    assert "\x1b[" not in result.stdout
    parsed = json.loads(result.stdout)
    assert parsed["ok"] is True
    assert result.stderr == ""


@pytest.mark.parametrize(
    "sub_args",
    (["--help"], ["check", "--help"]),
)
def check_subcommand_help(app: typer.Typer, sub_args: list[str]) -> None:
    result = runner.invoke(app, sub_args)
    assert result.exit_code == 0
    assert "Usage:" in result.stdout


def assert_root_cli_defers_heavy_imports(cli_module: str) -> None:
    probe = (
        f"import sys, {cli_module}; "
        "loaded = [m for m in ('pydantic', 'pydantic_settings') if m in sys.modules]; "
        "raise SystemExit(1 if loaded else 0)"
    )
    proc = subprocess.run(
        [sys.executable, "-B", "-c", probe], capture_output=True, text=True, check=False
    )
    assert proc.returncode == 0, proc.stderr
```
