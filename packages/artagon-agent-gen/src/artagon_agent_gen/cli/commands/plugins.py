"""Hardened Typer v2 `agent-gen plugins` subcommand group (compile, check, validate, schema)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Final

import typer

from artagon_agent_gen.cli.app import make_hardened_typer
from artagon_agent_gen.cli.commands._agent_ops import (
    build_cli_trust,
    ensure_confined_dir,
    write_confined_file,
)
from artagon_agent_gen.cli.output import (
    OutputFormat,
    emit_agent_drift_text,
    emit_domain_error,
    emit_json,
    emit_raw_stdout,
    make_stdout_console,
)
from artagon_agent_gen.domain.errors import DomainError, ExitCode
from artagon_agent_gen.ports.filesystem import WriteReport
from artagon_agent_gen.shell.bootstrap import AppContext, open_confined_root
from artagon_agent_gen.shell.templates._common import TemplateCompileResult
from artagon_agent_gen.shell.templates._io import (
    load_and_compile_plugin_bundle,
)
from artagon_agent_gen.shell.templates._preview import (
    ProjectionOutcome,
    artifact_lines,
    drift_stat,
    preview_lines,
    project_output,
)
from artagon_agent_gen.shell.templates.compiler import (
    PluginSchemaScope,
    render_plugin_schema,
    write_plugin_bundle,
)

plugins_app: Final[typer.Typer] = make_hardened_typer(
    name="plugins",
    help_text="Compile, check, validate, and export schemas for plugin bundles and marketplaces.",
)


commands_app = make_hardened_typer(name="commands", help_text="Generate standalone commands.")
rules_app = make_hardened_typer(name="rules", help_text="Generate standalone rules.")
plugins_app.add_typer(commands_app, name="commands")
plugins_app.add_typer(rules_app, name="rules")


def _write(result: TemplateCompileResult, path: Path, app_ctx: AppContext) -> WriteReport:
    ensure_confined_dir(path, app_ctx)
    with open_confined_root(app_ctx, path, writable=True) as root:
        report = write_plugin_bundle(result, root, app_ctx.fs)
    if report.error is not None:
        raise report.error
    return report


def _present(
    command: str,
    result: TemplateCompileResult,
    outcome: ProjectionOutcome,
    fmt: OutputFormat,
    *,
    stat: bool,
    diff: bool,
) -> None:
    payload, drift = outcome.payload, outcome.drift
    failed = outcome.code is ExitCode.DRIFT
    if stat:
        payload["stat"] = drift_stat(drift)
    if fmt is OutputFormat.JSON:
        emit_json(payload)
        return
    console = make_stdout_console()
    if failed:
        emit_agent_drift_text(drift)
    else:
        for line in artifact_lines(command, result, outcome.report):
            console.print(line, markup=False)
    for line in preview_lines(drift, stat=stat, diff=diff and not failed):
        console.print(line, markup=False)


def finish_projection(
    command: str,
    result: TemplateCompileResult,
    output_dir: Path,
    app_ctx: AppContext,
    output_format: OutputFormat,
    *,
    dry_run: bool,
    diff: bool,
    stat: bool,
    summary: dict[str, object] | None = None,
) -> None:
    outcome = project_output(
        command,
        result,
        output_dir,
        app_ctx,
        dry_run=dry_run,
        diff=diff,
        stat=stat,
        summary=result.to_summary_dict() if summary is None else summary,
        write=lambda: _write(result, output_dir, app_ctx),
    )
    _present(command, result, outcome, output_format, stat=stat, diff=diff)
    if outcome.code is ExitCode.DRIFT:
        raise typer.Exit(code=int(outcome.code))


_Spec = Annotated[Path, typer.Argument(help="Bundle specification (.yaml, .yml, .json).")]
_Output = Annotated[Path, typer.Option("--output-dir", "-o")]
_Format = Annotated[OutputFormat, typer.Option("--format", "-f")]
_Targets = Annotated[str | None, typer.Option("--targets", "-t")]


def _plugin_operation(
    ctx: typer.Context,
    operation: str,
    spec: Path,
    output_dir: Path,
    command_targets: str | None,
    rule_targets: str | None,
    hook_targets: str | None,
    scope: str,
    allow_bundled_hooks: bool,
    output_format: OutputFormat,
    dry_run: bool,
    diff: bool,
    stat: bool,
    targets: str | None,
) -> None:
    parent = ctx.parent.info_name if ctx.parent else None
    family = parent if parent in ("commands", "rules") else "plugins"
    command = f"plugins {family} {operation}" if family != "plugins" else f"plugins {operation}"
    app_ctx, trust = build_cli_trust(ctx, allow_bundled_hooks=allow_bundled_hooks)
    try:
        result = load_and_compile_plugin_bundle(
            spec,
            family=family,
            targets=targets,
            command_targets=command_targets,
            rule_targets=rule_targets,
            hook_targets=hook_targets,
            scope=scope,
            app_ctx=app_ctx,
            trust=trust,
        )
        finish_projection(
            command,
            result,
            output_dir,
            app_ctx,
            output_format,
            dry_run=dry_run,
            diff=diff,
            stat=stat,
        )
    except DomainError as exc:
        emit_domain_error(output_format, command, exc)
        raise typer.Exit(code=int(exc.exit_code)) from None


@plugins_app.command("compile")
@commands_app.command("compile")
@rules_app.command("compile")
def cmd_plugins_compile(
    ctx: typer.Context,
    spec: _Spec,
    output_dir: _Output = Path("."),
    command_targets: str | None = None,
    rule_targets: str | None = None,
    hook_targets: str | None = None,
    scope: str = "project",
    allow_bundled_hooks: bool = False,
    output_format: _Format = OutputFormat.TEXT,
    targets: _Targets = None,
    dry_run: bool = False,
    diff: Annotated[bool, typer.Option("--diff/--no-diff")] = False,
    stat: bool = False,
) -> None:
    """Compile the selected specification."""
    _plugin_operation(
        ctx,
        "compile",
        spec,
        output_dir,
        command_targets,
        rule_targets,
        hook_targets,
        scope,
        allow_bundled_hooks,
        output_format,
        dry_run,
        diff,
        stat,
        targets,
    )


@plugins_app.command("check")
@commands_app.command("check")
@rules_app.command("check")
def cmd_plugins_check(
    ctx: typer.Context,
    spec: _Spec,
    output_dir: _Output = Path("."),
    command_targets: str | None = None,
    rule_targets: str | None = None,
    hook_targets: str | None = None,
    scope: str = "project",
    allow_bundled_hooks: bool = False,
    output_format: _Format = OutputFormat.TEXT,
    targets: _Targets = None,
    diff: Annotated[bool, typer.Option("--diff/--no-diff")] = True,
    stat: bool = False,
) -> None:
    """Check the selected specification."""
    _plugin_operation(
        ctx,
        "check",
        spec,
        output_dir,
        command_targets,
        rule_targets,
        hook_targets,
        scope,
        allow_bundled_hooks,
        output_format,
        False,
        diff,
        stat,
        targets,
    )


@plugins_app.command("validate")
@commands_app.command("validate")
@rules_app.command("validate")
def cmd_plugins_validate(
    ctx: typer.Context,
    spec: _Spec,
    command_targets: str | None = None,
    rule_targets: str | None = None,
    hook_targets: str | None = None,
    scope: str = "project",
    allow_bundled_hooks: bool = False,
    output_format: _Format = OutputFormat.TEXT,
    targets: _Targets = None,
) -> None:
    """Validate the selected specification."""
    _plugin_operation(
        ctx,
        "validate",
        spec,
        Path("."),
        command_targets,
        rule_targets,
        hook_targets,
        scope,
        allow_bundled_hooks,
        output_format,
        False,
        False,
        False,
        targets,
    )


@plugins_app.command("schema")
def cmd_plugins_schema(
    ctx: typer.Context,
    scope: Annotated[PluginSchemaScope, typer.Option("--scope")] = PluginSchemaScope.BUNDLE,
    output: Annotated[
        Path | None, typer.Option("--output", "-o", help="Confined output path.")
    ] = None,
    output_format: _Format = OutputFormat.TEXT,
) -> None:
    """Export deterministic Draft 2020-12 JSON Schema for plugin and template models."""
    app_ctx, _ = build_cli_trust(ctx)
    rendered = render_plugin_schema(scope)
    if output is not None:
        try:
            write_confined_file(output, rendered.encode("utf-8"), app_ctx)
        except DomainError as exc:
            emit_domain_error(output_format, "plugins schema", exc)
            raise typer.Exit(code=int(exc.exit_code)) from None
        return
    emit_raw_stdout(rendered)


__all__ = ["plugins_app"]
