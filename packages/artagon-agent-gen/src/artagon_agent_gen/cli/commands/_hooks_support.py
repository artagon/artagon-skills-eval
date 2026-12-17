"""Shared option types, trust/routing builders, and text/JSON emitters for ``agent-gen hooks``."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated

import typer

from artagon_agent_gen.cli.commands._agent_ops import build_cli_trust
from artagon_agent_gen.cli.output import (
    OutputFormat,
    emit_json,
    escape_markup,
    make_stdout_console,
)
from artagon_agent_gen.cli.trust import build_operator_trust
from artagon_agent_gen.domain.collections import pmap_from
from artagon_agent_gen.domain.errors import ExitCode
from artagon_agent_gen.domain.hooks.models import OperatorTrustContext
from artagon_agent_gen.domain.hooks.policy_routing import (
    DEFAULT_DISPATCH_COMMAND,
    DEFAULT_HOOK_SERVER_PORT,
    PolicyRouting,
)
from artagon_agent_gen.domain.primitives import RawKebabSlug, RawSha256Hex
from artagon_agent_gen.shell.bootstrap import AppContext
from artagon_agent_gen.shell.hooks._delegate import (
    default_dev_release_dir,
    resolve_hooks_binary,
    try_resolve_hooks_binary,
)
from artagon_agent_gen.shell.hooks._trust_pins import merge_hook_pins
from artagon_agent_gen.shell.hooks.compiler import HookCompileResult

FastServerOpt = Annotated[
    bool,
    typer.Option("--fast-server", help="Route policy rules via UDS agent-gen-hook-dispatch."),
]
PortOpt = Annotated[
    int,
    typer.Option("--hook-server-port", min=1, max=65535, help="Loopback hook-server port."),
]
LoopbackHttpOpt = Annotated[
    bool,
    typer.Option("--allow-loopback-http", help="Use http:// instead of https:// on 127.0.0.1."),
]
AllowlistOpt = Annotated[
    Path | None,
    typer.Option("--hook-allowlist", help="User-scope hook-trust/v1 TOML pin file."),
]
PinsOpt = Annotated[
    list[str] | None,
    typer.Option("--trust-hook-sha256", help="Repeatable <bundle>=<64-hex> bundle pin."),
]
DEFAULT_PORT = DEFAULT_HOOK_SERVER_PORT


def _resolve_dispatch_command(*, require_binary: bool) -> str:
    env = os.environ
    dev_dir = default_dev_release_dir()
    if require_binary:
        return str(resolve_hooks_binary("dispatch", env=env, dev_release_dir=dev_dir))
    resolved = try_resolve_hooks_binary("dispatch", env=env, dev_release_dir=dev_dir)
    return DEFAULT_DISPATCH_COMMAND if resolved is None else str(resolved)


def build_policy_routing(
    *,
    fast_server: bool,
    port: int,
    allow_loopback_http: bool,
    require_dispatch_binary: bool = True,
) -> PolicyRouting:
    """Build operator-selected policy routing, binding authenticated dispatch path when deployed."""
    return PolicyRouting(
        mode="dispatch" if fast_server else "http",
        port=port,
        allow_loopback_http=allow_loopback_http,
        dispatch_command=(
            _resolve_dispatch_command(require_binary=require_dispatch_binary)
            if fast_server
            else DEFAULT_DISPATCH_COMMAND
        ),
    )


def build_hooks_trust(
    ctx: typer.Context,
    *,
    allow_bundled_hooks: bool,
    hook_allowlist: Path | None,
    trust_pins: list[str] | None,
    project_roots: tuple[Path, ...],
) -> tuple[AppContext, OperatorTrustContext]:
    """Merge CLI trust flags with user-scope bundle pins into one sealed trust context."""
    app_ctx, trust = build_cli_trust(ctx, allow_bundled_hooks=allow_bundled_hooks)
    pins = merge_hook_pins(hook_allowlist, trust_pins or [], project_roots=project_roots)
    if pins is None:
        return app_ctx, trust
    allowlist = pmap_from({RawKebabSlug(k): RawSha256Hex(v) for k, v in pins.items()})
    return app_ctx, build_operator_trust(
        trust_bundled_hooks=trust.trust_bundled_hooks,
        trust_project_stdio_mcp=trust.trust_project_stdio_mcp,
        trust_dynamic_dsl=trust.trust_dynamic_dsl,
        hook_allowlist=allowlist,
    )


def project_roots_for(*paths: Path) -> tuple[Path, ...]:
    """Directories whose contents count as project scope for pin-file refusal."""
    roots = [Path.cwd()]
    for path in paths:
        roots.append(path if path.is_dir() else path.parent)
    return tuple(roots)


def _emit_hooks_text(
    command: str,
    result: HookCompileResult,
    *,
    written: tuple[str, ...],
    unchanged: tuple[str, ...],
) -> None:
    console = make_stdout_console()
    safe_cmd = escape_markup(command)
    console.print(
        f"[green][OK][/green] command={safe_cmd} artifacts={len(result.files)} "
        f"written={len(written)} unchanged={len(unchanged)} warnings={len(result.warnings)}"
    )
    written_set, unchanged_set = set(written), set(unchanged)
    for art in result.artifacts:
        rel = str(art.rel_path)
        state = (
            "written"
            if rel in written_set
            else ("unchanged" if rel in unchanged_set else "planned")
        )
        console.print(
            f"  - [{state}] {rel} ({art.target.value}, {len(art.content)} B)", markup=False
        )
    if result.policy_ir is not None:
        ir = result.policy_ir
        rel = str(ir.rel_path)
        state = (
            "written"
            if rel in written_set
            else ("unchanged" if rel in unchanged_set else "planned")
        )
        console.print(f"  - [{state}] {rel} (hook-policy/v1, sha256={ir.sha256})", markup=False)
    for warn in result.warnings:
        console.print(f"  ! [warn] {warn}", markup=False)


def emit_hooks_ok(
    output_format: OutputFormat,
    command: str,
    result: HookCompileResult,
    *,
    extra_json: dict[str, object],
    written: tuple[str, ...] = (),
    unchanged: tuple[str, ...] = (),
) -> None:
    """Emit the success envelope (JSON) or escaped text summary for a hooks command."""
    if output_format is OutputFormat.JSON:
        emit_json(
            {
                "ok": True,
                "command": command,
                "exit_code": int(ExitCode.OK),
                **result.to_summary_dict(),
                **extra_json,
            }
        )
        return
    _emit_hooks_text(command, result, written=written, unchanged=unchanged)


__all__ = [
    "DEFAULT_PORT",
    "AllowlistOpt",
    "FastServerOpt",
    "LoopbackHttpOpt",
    "PinsOpt",
    "PortOpt",
    "build_hooks_trust",
    "build_policy_routing",
    "emit_hooks_ok",
    "project_roots_for",
]
