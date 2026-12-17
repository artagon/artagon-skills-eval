"""Hardened Typer `agent-gen skills` subcommand group (validate, compile, check, inspect, pack, schema)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Final

import typer

from artagon_agent_gen.cli.app import make_hardened_typer
from artagon_agent_gen.cli.commands._agent_ops import build_cli_trust, write_confined_file
from artagon_agent_gen.cli.commands.plugins import finish_projection
from artagon_agent_gen.cli.output import (
    OutputFormat,
    emit_domain_error,
    emit_json,
    emit_raw_stdout,
    escape_markup,
    make_stderr_console,
    make_stdout_console,
)
from artagon_agent_gen.domain.errors import DomainError, ExitCode
from artagon_agent_gen.domain.skills.diagnostics import (
    SkillComplianceProfile,
)
from artagon_agent_gen.shell.loaders.skills import load_skill_bundle
from artagon_agent_gen.shell.skills._cli_format import (
    build_inspect_json,
    build_pack_json,
    format_compile_artifact_lines,
    validation_lines,
    validation_payload,
)
from artagon_agent_gen.shell.skills._cli_helpers import (
    pack_dir_or_spec,
    parse_archive_format,
    parse_skill_targets,
    unpack_to_dir,
    validate_path,
)
from artagon_agent_gen.shell.skills.compiler import (
    SkillSchemaScope,
    compile_skill_bundle,
    render_skill_schema,
)
from artagon_agent_gen.shell.templates._components import load_skill_projection

skills_app: Final[typer.Typer] = make_hardened_typer(
    name="skills",
    help_text="Validate, compile, drift-check, inspect, pack, and export Agent Skills schemas.",
)

_SpecArg = Annotated[Path, typer.Argument(help="Skill bundle or template spec (.yaml/.yml/.json).")]
_OutDirOpt = Annotated[Path, typer.Option("--output-dir", "-o", help="Root directory for outputs.")]
_TargetsOpt = Annotated[
    str | None, typer.Option("--targets", "-t", help="Comma-separated targets.")
]
_HooksOpt = Annotated[
    bool, typer.Option("--allow-bundled-hooks", help="Authorize emitting Claude skill hooks.")
]
_FormatOpt = Annotated[OutputFormat, typer.Option("--format", "-f", help="Output: text or json.")]


apm_app = make_hardened_typer(name="apm", help_text="Compile and verify APM package metadata.")
skills_app.add_typer(apm_app, name="apm")


@skills_app.command("validate")
def cmd_skills_validate(
    ctx: typer.Context,
    paths: Annotated[
        list[Path], typer.Argument(help="Skill directories, archives or skill specifications.")
    ],
    profile: SkillComplianceProfile = SkillComplianceProfile.PORTABLE,
    output_format: _FormatOpt = OutputFormat.TEXT,
    recursive: bool = False,
) -> None:
    app_ctx, _ = build_cli_trust(ctx)
    try:
        reports = [
            report for path in paths for report in validate_path(path, profile, recursive, app_ctx)
        ]
    except DomainError as exc:
        emit_domain_error(output_format, "skills validate", exc)
        raise typer.Exit(code=int(exc.exit_code)) from None
    ok = all(report.ok for report in reports)
    if output_format is OutputFormat.JSON:
        emit_json(validation_payload(reports))
    else:
        for report in reports:
            console = make_stdout_console() if report.ok else make_stderr_console()
            for line in validation_lines(report):
                console.print(line, markup=False)
    if not ok:
        raise typer.Exit(code=int(ExitCode.VALIDATION))


@skills_app.command("unpack")
def cmd_skills_unpack(
    ctx: typer.Context,
    archive: _SpecArg,
    output_dir: _OutDirOpt,
    validate_profile: SkillComplianceProfile | None = None,
    output_format: _FormatOpt = OutputFormat.TEXT,
) -> None:
    app_ctx, _ = build_cli_trust(ctx)
    try:
        result = unpack_to_dir(archive, output_dir, validate_profile, app_ctx)
    except DomainError as exc:
        emit_domain_error(output_format, "skills unpack", exc)
        raise typer.Exit(code=int(exc.exit_code)) from None
    if output_format is OutputFormat.JSON:
        emit_json(
            {"ok": True, "exit_code": 0, "command": "skills unpack", **result.to_summary_dict()}
        )
    else:
        make_stdout_console().print(f"Unpacked {len(result.written)} files.")


def _project(
    ctx: typer.Context,
    verb: str,
    spec: Path,
    output_dir: Path,
    targets: str | None,
    allow_bundled_hooks: bool,
    output_format: OutputFormat,
    dry_run: bool,
    diff: bool,
    stat: bool,
) -> None:
    apm = ctx.parent is not None and ctx.parent.info_name == "apm"
    command = f"skills apm {verb}" if apm else f"skills {verb}"
    app_ctx, trust = build_cli_trust(ctx, allow_bundled_hooks=allow_bundled_hooks)
    try:
        projection, summary = load_skill_projection(spec, app_ctx.fs, targets, trust, apm=apm)
        finish_projection(
            command,
            projection,
            output_dir,
            app_ctx,
            output_format,
            dry_run=dry_run,
            diff=diff,
            stat=stat,
            summary=summary,
        )
    except DomainError as exc:
        emit_domain_error(output_format, command, exc)
        raise typer.Exit(code=int(exc.exit_code)) from None


@skills_app.command("compile")
@apm_app.command("compile")
@apm_app.command("validate")
def cmd_skills_compile(
    ctx: typer.Context,
    spec: _SpecArg,
    output_dir: _OutDirOpt = Path("."),
    targets: _TargetsOpt = None,
    allow_bundled_hooks: _HooksOpt = False,
    output_format: _FormatOpt = OutputFormat.TEXT,
    dry_run: bool = False,
    diff: Annotated[bool, typer.Option("--diff/--no-diff")] = False,
    stat: bool = False,
) -> None:
    _project(
        ctx,
        "validate" if ctx.info_name == "validate" else "compile",
        spec,
        output_dir,
        targets,
        allow_bundled_hooks,
        output_format,
        dry_run,
        diff,
        stat,
    )


@skills_app.command("check")
@apm_app.command("check")
def cmd_skills_check(
    ctx: typer.Context,
    spec: _SpecArg,
    output_dir: _OutDirOpt = Path("."),
    targets: _TargetsOpt = None,
    allow_bundled_hooks: _HooksOpt = False,
    output_format: _FormatOpt = OutputFormat.TEXT,
    dry_run: bool = False,
    diff: Annotated[bool, typer.Option("--diff/--no-diff")] = True,
    stat: bool = False,
) -> None:
    _project(
        ctx,
        "check",
        spec,
        output_dir,
        targets,
        allow_bundled_hooks,
        output_format,
        dry_run,
        diff,
        stat,
    )


@skills_app.command("inspect")
def cmd_skills_inspect(
    ctx: typer.Context,
    spec: _SpecArg,
    targets: _TargetsOpt = None,
    allow_bundled_hooks: _HooksOpt = False,
    output_format: _FormatOpt = OutputFormat.TEXT,
) -> None:
    """Inspect skill metadata, extensions, and planned artifacts without writing disk."""
    app_ctx, trust = build_cli_trust(ctx, allow_bundled_hooks=allow_bundled_hooks)
    try:
        bundle = load_skill_bundle(spec, fs=app_ctx.fs)
        result = compile_skill_bundle(bundle, targets=parse_skill_targets(targets), trust=trust)
    except DomainError as exc:
        emit_domain_error(output_format, "skills inspect", exc)
        raise typer.Exit(code=int(exc.exit_code)) from None
    if output_format is OutputFormat.JSON:
        emit_json(build_inspect_json(bundle, result))
        return
    for line in format_compile_artifact_lines(result):
        make_stdout_console().print(line, markup=False)


@skills_app.command("pack")
def cmd_skills_pack(
    ctx: typer.Context,
    source: Annotated[Path, typer.Argument(help="On-disk skill directory or skill bundle spec.")],
    output: Annotated[Path, typer.Option("--output", "-o", help="Destination archive file path.")],
    archive_format: Annotated[
        str, typer.Option("--archive-format", help="Archive format: zip or tar.gz.")
    ] = "zip",
    targets: _TargetsOpt = None,
    allow_bundled_hooks: _HooksOpt = False,
    output_format: _FormatOpt = OutputFormat.TEXT,
    profile: SkillComplianceProfile = SkillComplianceProfile.PORTABLE,
    exclude: Annotated[list[str] | None, typer.Option("--exclude")] = None,
    prefix: Annotated[str | None, typer.Option("--prefix")] = None,
) -> None:
    """Pack a skill directory or compiled spec into a deterministic .zip or .tar.gz archive."""
    app_ctx, trust = build_cli_trust(ctx, allow_bundled_hooks=allow_bundled_hooks)
    try:
        packed = pack_dir_or_spec(
            source,
            archive_format=parse_archive_format(archive_format),
            prefix=prefix,
            exclude=tuple(exclude or ()),
            profile=profile,
            targets=parse_skill_targets(targets),
            trust=trust,
            fs=app_ctx.fs,
        )
        write_confined_file(output, packed.archive_bytes, app_ctx)
    except DomainError as exc:
        emit_domain_error(output_format, "skills pack", exc)
        raise typer.Exit(code=int(exc.exit_code)) from None
    if output_format is OutputFormat.JSON:
        emit_json(build_pack_json(output, packed))
        return
    console = make_stdout_console()
    console.print(
        f"[green][OK][/green] command=skills pack format={escape_markup(packed.archive_format)} "
        f"entries={len(packed.entries)} bytes={len(packed.archive_bytes)}"
    )
    console.print(f"  -> {output} (sha256={packed.sha256})", markup=False)


@skills_app.command("schema")
def cmd_skills_schema(
    ctx: typer.Context,
    scope: Annotated[SkillSchemaScope, typer.Option("--scope")] = SkillSchemaScope.BUNDLE,
    output: Annotated[
        Path | None, typer.Option("--output", "-o", help="Optional confined output path.")
    ] = None,
    output_format: _FormatOpt = OutputFormat.TEXT,
) -> None:
    """Export deterministic Draft 2020-12 JSON Schema for skill and APM specifications."""
    app_ctx, _ = build_cli_trust(ctx)
    rendered = render_skill_schema(scope)
    if output is not None:
        try:
            write_confined_file(output, rendered.encode("utf-8"), app_ctx)
        except DomainError as exc:
            emit_domain_error(output_format, "skills schema", exc)
            raise typer.Exit(code=int(exc.exit_code)) from None
        return
    emit_raw_stdout(rendered)


__all__ = ["skills_app"]
