"""``agent-gen hooks {serve,dispatch,pin,verify,status}``: pass-through to the Rust binaries."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping, Sequence
from types import MappingProxyType
from typing import Final

import typer

from artagon_agent_gen.cli.output import OutputFormat, emit_domain_error
from artagon_agent_gen.domain.errors import DomainError
from artagon_agent_gen.shell.hooks._delegate import (
    HooksBinary,
    current_process_exec_allowed,
    default_dev_release_dir,
    resolve_hooks_binary,
    run_delegate,
)

_PASSTHROUGH: Final[Mapping[str, object]] = MappingProxyType(
    {
        "allow_extra_args": True,
        "ignore_unknown_options": True,
        "help_option_names": (),
    }
)
_DELEGATES: Final[tuple[tuple[str, HooksBinary, str], ...]] = (
    ("serve", "hooks", "Run the Rust hook server (agent-gen-hooks serve; UDS/TLS/stdio)."),
    ("dispatch", "dispatch", "Run the UDS dispatch micro-client (agent-gen-hook-dispatch)."),
    ("pin", "hooks", "Pin raw SHA-256 digests into user-scope trust.toml (agent-gen-hooks pin)."),
    ("verify", "hooks", "Verify policy IR and bundle pins (agent-gen-hooks verify)."),
    ("status", "hooks", "Report hook-server status (agent-gen-hooks status)."),
)


def _wants_json(args: Sequence[str]) -> bool:
    for idx, arg in enumerate(args):
        if arg == "--":
            return False
        if arg in {"--format=json", "-fjson"}:
            return True
        if arg in {"--format", "-f"} and args[idx + 1 : idx + 2] == ["json"]:
            return True
    return False


def delegate_argv(name: str, kind: HooksBinary, extra: Sequence[str]) -> list[str]:
    """Build the Rust argv: ``dispatch`` has no subcommand; others prepend ``name``."""
    return list(extra) if kind == "dispatch" else [name, *extra]


def _make_command(name: str, kind: HooksBinary) -> Callable[[typer.Context], None]:
    def _command(ctx: typer.Context) -> None:
        extra = [str(arg) for arg in ctx.args]
        try:
            binary = resolve_hooks_binary(
                kind, env=os.environ, dev_release_dir=default_dev_release_dir()
            )
        except DomainError as exc:
            fmt = OutputFormat.JSON if _wants_json(extra) else OutputFormat.TEXT
            emit_domain_error(fmt, f"hooks {name}", exc)
            raise typer.Exit(code=int(exc.exit_code)) from None
        code = run_delegate(
            binary,
            delegate_argv(name, kind, extra),
            use_exec=current_process_exec_allowed(),
            env=os.environ,
        )
        raise typer.Exit(code=code)

    _command.__name__ = f"cmd_hooks_{name}"
    return _command


def register_delegate_commands(app: typer.Typer) -> None:
    """Register the Rust pass-through commands on the ``hooks`` Typer group."""
    for name, kind, help_text in _DELEGATES:
        ctx_settings: dict[str, object] = {
            **dict(_PASSTHROUGH),
            "help_option_names": [],
        }
        _ = app.command(name, help=help_text, context_settings=ctx_settings)(
            _make_command(name, kind)
        )


__all__ = ["delegate_argv", "register_delegate_commands"]
