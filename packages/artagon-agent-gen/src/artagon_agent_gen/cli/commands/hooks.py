"""Hardened Typer `agent-gen hooks` group: compile/check/validate/schema + Rust delegation."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Final

import typer

from artagon_agent_gen.cli.app import make_hardened_typer
from artagon_agent_gen.cli.commands._agent_ops import (
    build_cli_trust,
    ensure_confined_dir,
    write_confined_file,
)
from artagon_agent_gen.cli.commands._hooks_delegate import register_delegate_commands
from artagon_agent_gen.cli.commands._hooks_support import (
    DEFAULT_PORT,
    AllowlistOpt,
    FastServerOpt,
    LoopbackHttpOpt,
    PinsOpt,
    PortOpt,
    build_hooks_trust,
    build_policy_routing,
    emit_hooks_ok,
    project_roots_for,
)
from artagon_agent_gen.cli.output import (
    OutputFormat,
    emit_agent_drift_text,
    emit_domain_error,
    emit_json,
    emit_raw_stdout,
)
from artagon_agent_gen.domain.config.drift import DriftReport
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.shell.bootstrap import AppContext, open_confined_root
from artagon_agent_gen.shell.hooks._cli_helpers import check_hooks_in_dir, load_and_compile_hooks
from artagon_agent_gen.shell.hooks.compiler import (
    HookCompileResult,
    HookSchemaScope,
    render_hook_schema,
    write_hook_bundle,
)

hooks_app: Final[typer.Typer] = make_hardened_typer(
    name="hooks",
    help_text="Compile, check, validate, and export schemas for multi-harness hook bundles.",
)

SpecArg = Annotated[Path, typer.Argument(help="Hook bundle path (.yaml, .yml, or .json).")]
TargetsOpt = Annotated[str | None, typer.Option("--targets", "-t", help="CSV targets.")]
ScopeOpt = Annotated[str, typer.Option("--scope", help="Scope: project or user.")]
FormatOpt = Annotated[
    OutputFormat, typer.Option("--format", "-f", help="Output format: text or json.")
]
BundledOpt = Annotated[
    bool, typer.Option("--allow-bundled-hooks", help="Authorize emitting executable hooks.")
]


@dataclass(frozen=True, slots=True, kw_only=True)
class _HooksOptions:
    targets: str | None
    scope: str
    allow_bundled_hooks: bool
    hook_allowlist: Path | None
    trust_pins: list[str] | None
    fast_server: bool
    port: int
    allow_loopback_http: bool


def _compile(
    ctx: typer.Context,
    spec: Path,
    opts: _HooksOptions,
    *,
    extra_roots: tuple[Path, ...] = (),
    require_dispatch_binary: bool = True,
) -> tuple[HookCompileResult, AppContext]:
    app_ctx, trust = build_hooks_trust(
        ctx,
        allow_bundled_hooks=opts.allow_bundled_hooks,
        hook_allowlist=opts.hook_allowlist,
        trust_pins=opts.trust_pins,
        project_roots=project_roots_for(spec, *extra_roots),
    )
    routing = build_policy_routing(
        fast_server=opts.fast_server,
        port=opts.port,
        allow_loopback_http=opts.allow_loopback_http,
        require_dispatch_binary=require_dispatch_binary,
    )
    result = load_and_compile_hooks(
        spec,
        targets=opts.targets,
        scope=opts.scope,
        app_ctx=app_ctx,
        trust=trust,
        routing=routing,
    )
    return result, app_ctx


@hooks_app.command("compile")
def cmd_hooks_compile(
    ctx: typer.Context,
    spec: SpecArg,
    output_dir: Annotated[Path, typer.Option("--output-dir", "-o", help="Output root.")] = Path(
        "."
    ),
    targets: TargetsOpt = None,
    scope: ScopeOpt = "project",
    allow_bundled_hooks: BundledOpt = False,
    hook_allowlist: AllowlistOpt = None,
    trust_hook_sha256: PinsOpt = None,
    fast_server: FastServerOpt = False,
    hook_server_port: PortOpt = DEFAULT_PORT,
    allow_loopback_http: LoopbackHttpOpt = False,
    output_format: FormatOpt = OutputFormat.TEXT,
) -> None:
    """Compile a canonical HookBundle (+ hook-policy/v1 IR) and write hook files atomically."""
    opts = _HooksOptions(
        targets=targets,
        scope=scope,
        allow_bundled_hooks=allow_bundled_hooks,
        hook_allowlist=hook_allowlist,
        trust_pins=trust_hook_sha256,
        fast_server=fast_server,
        port=hook_server_port,
        allow_loopback_http=allow_loopback_http,
    )
    try:
        result, app_ctx = _compile(ctx, spec, opts, extra_roots=(output_dir,))
        ensure_confined_dir(output_dir, app_ctx)
        with open_confined_root(app_ctx, output_dir, writable=True) as root:
            report = write_hook_bundle(result, root, app_ctx.fs)
        if report.error is not None:
            raise report.error
    except DomainError as exc:
        emit_domain_error(output_format, "hooks compile", exc)
        raise typer.Exit(code=int(exc.exit_code)) from None
    written = tuple(str(p) for p in report.written)
    unchanged = tuple(str(p) for p in report.unchanged)
    failed_at = str(report.failed_at) if report.failed_at is not None else None
    emit_hooks_ok(
        output_format,
        "hooks compile",
        result,
        written=written,
        unchanged=unchanged,
        extra_json={
            "write_report": {
                "written": list(written),
                "unchanged": list(unchanged),
                "failed_at": failed_at,
            }
        },
    )


def _emit_drift_failure(
    output_format: OutputFormat, result: HookCompileResult, drift: DriftReport
) -> None:
    if output_format is OutputFormat.JSON:
        emit_json(
            {
                "ok": False,
                "command": "hooks check",
                "exit_code": int(ExitCode.DRIFT),
                "reason_code": ReasonCode.DRIFT_DETECTED.value,
                "drifts": [entry.to_dict() for entry in drift.entries],
                "warnings": list(result.warnings),
            }
        )
    else:
        emit_agent_drift_text(drift)


@hooks_app.command("check")
def cmd_hooks_check(
    ctx: typer.Context,
    spec: SpecArg,
    output_dir: Annotated[Path, typer.Option("--output-dir", "-o", help="Root to verify.")] = Path(
        "."
    ),
    targets: TargetsOpt = None,
    scope: ScopeOpt = "project",
    allow_bundled_hooks: BundledOpt = False,
    hook_allowlist: AllowlistOpt = None,
    trust_hook_sha256: PinsOpt = None,
    fast_server: FastServerOpt = False,
    hook_server_port: PortOpt = DEFAULT_PORT,
    allow_loopback_http: LoopbackHttpOpt = False,
    output_format: FormatOpt = OutputFormat.TEXT,
) -> None:
    """Check generated hook files (+ policy IR) against disk read-only (exit 10 on drift)."""
    opts = _HooksOptions(
        targets=targets,
        scope=scope,
        allow_bundled_hooks=allow_bundled_hooks,
        hook_allowlist=hook_allowlist,
        trust_pins=trust_hook_sha256,
        fast_server=fast_server,
        port=hook_server_port,
        allow_loopback_http=allow_loopback_http,
    )
    try:
        result, app_ctx = _compile(ctx, spec, opts, extra_roots=(output_dir,))
        drift = check_hooks_in_dir(result, output_dir, app_ctx)
    except DomainError as exc:
        emit_domain_error(output_format, "hooks check", exc)
        raise typer.Exit(code=int(exc.exit_code)) from None
    if drift.has_drift:
        _emit_drift_failure(output_format, result, drift)
        raise typer.Exit(code=int(ExitCode.DRIFT))
    emit_hooks_ok(
        output_format,
        "hooks check",
        result,
        unchanged=tuple(str(a.rel_path) for a in result.files),
        extra_json={"drifts": []},
    )


@hooks_app.command("validate")
def cmd_hooks_validate(
    ctx: typer.Context,
    spec: SpecArg,
    targets: TargetsOpt = None,
    scope: ScopeOpt = "project",
    allow_bundled_hooks: BundledOpt = False,
    hook_allowlist: AllowlistOpt = None,
    trust_hook_sha256: PinsOpt = None,
    fast_server: FastServerOpt = False,
    hook_server_port: PortOpt = DEFAULT_PORT,
    allow_loopback_http: LoopbackHttpOpt = False,
    output_format: FormatOpt = OutputFormat.TEXT,
) -> None:
    """Validate a HookBundle schema, trust gate, policy IR, and projections in memory."""
    opts = _HooksOptions(
        targets=targets,
        scope=scope,
        allow_bundled_hooks=allow_bundled_hooks,
        hook_allowlist=hook_allowlist,
        trust_pins=trust_hook_sha256,
        fast_server=fast_server,
        port=hook_server_port,
        allow_loopback_http=allow_loopback_http,
    )
    try:
        result, _ = _compile(ctx, spec, opts, require_dispatch_binary=False)
    except DomainError as exc:
        emit_domain_error(output_format, "hooks validate", exc)
        raise typer.Exit(code=int(exc.exit_code)) from None
    emit_hooks_ok(
        output_format,
        "hooks validate",
        result,
        extra_json={"artifact_count": len(result.artifacts)},
    )


@hooks_app.command("schema")
def cmd_hooks_schema(
    ctx: typer.Context,
    scope: Annotated[
        HookSchemaScope, typer.Option("--scope", help="Schema root: bundle or rule.")
    ] = HookSchemaScope.BUNDLE,
    output: Annotated[
        Path | None, typer.Option("--output", "-o", help="Confined output path.")
    ] = None,
    output_format: Annotated[
        OutputFormat, typer.Option("--format", "-f", help="Error output format: text or json.")
    ] = OutputFormat.TEXT,
) -> None:
    """Export deterministic Draft 2020-12 JSON Schema for HookBundle or HookRule."""
    app_ctx, _ = build_cli_trust(ctx)
    rendered = render_hook_schema(scope)
    if output is not None:
        try:
            write_confined_file(output, rendered.encode("utf-8"), app_ctx)
        except DomainError as exc:
            emit_domain_error(output_format, "hooks schema", exc)
            raise typer.Exit(code=int(exc.exit_code)) from None
        return
    emit_raw_stdout(rendered)


register_delegate_commands(hooks_app)

__all__ = ["hooks_app"]
