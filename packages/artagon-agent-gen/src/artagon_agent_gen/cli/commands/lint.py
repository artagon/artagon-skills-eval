"""Lazy top-level `agent-gen lint` command supporting text, JSON, SARIF, `--fix`, and schemas."""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Annotated, Final

import typer

from artagon_agent_gen.cli.app import CLI_VERSION, make_hardened_typer
from artagon_agent_gen.cli.output import emit_raw_stdout
from artagon_agent_gen.domain.errors import DomainError, ExitCode
from artagon_agent_gen.domain.lint.models import LintFailOn, LintReport
from artagon_agent_gen.domain.lint.rules import build_lint_policy
from artagon_agent_gen.domain.lint.sarif import build_sarif_report
from artagon_agent_gen.domain.result import Error
from artagon_agent_gen.domain.skills.diagnostics import SkillComplianceProfile
from artagon_agent_gen.shell.lint.runner import LintOptions, run_lint
from artagon_agent_gen.shims.terminal_safe import TerminalSafe, dumps_terminal_safe_json


class LintFormatOption(StrEnum):
    """CLI output format selector for `agent-gen lint`."""

    TEXT = "text"
    JSON = "json"
    SARIF = "sarif"


class LintFailOnOption(StrEnum):
    """CLI fail-on severity threshold for `agent-gen lint`."""

    ERROR = "error"
    WARNING = "warning"


lint_app: Final[typer.Typer] = make_hardened_typer(
    name="lint",
    help_text="Lint skills, plugins, Markdown trees, and specs with AST links and schemas.",
)


def _emit_safe_json(payload: object) -> None:
    emit_raw_stdout(dumps_terminal_safe_json(payload, indent=2, sort_keys=True) + "\n")


def _emit_lint_error(fmt: LintFormatOption, err: DomainError) -> None:
    if fmt in (LintFormatOption.JSON, LintFormatOption.SARIF):
        _emit_safe_json({"command": "lint", **err.to_dict()})
        return
    import sys

    safe_msg = TerminalSafe.of(
        f"[FAILED (exit {int(err.exit_code)})] command=lint reason={err.reason_code}\n{err}\n"
    )
    _ = sys.stderr.write(safe_msg.text)
    _ = sys.stderr.flush()


def _emit_lint_text(report: LintReport, fail_on: LintFailOn) -> None:
    status = "FAILED" if report.should_fail(fail_on) else "OK"
    lines: list[str] = [
        (
            f"[{status}] command=lint files={report.files_scanned} "
            f"errors={report.error_count} warnings={report.warning_count} "
            f"info={report.info_count} fixes={len(report.fixes)} "
            f"schemas={report.schemas_verified}"
        )
    ]
    for fix in report.fixes:
        lines.append(f"  * [fixed] {fix.path} ({fix.rule_id}): {fix.description}")
    for finding in report.findings:
        loc = (
            f"{finding.path}:{finding.span.line}:{finding.span.column}"
            if finding.span is not None
            else finding.path
        )
        lines.append(
            f"  ! [{finding.severity.value}] {finding.rule_id} ({finding.code}) "
            f"{loc}: {finding.message}"
        )
    emit_raw_stdout(TerminalSafe.of("\n".join(lines) + "\n").text)


def _emit_lint_report(
    output_format: LintFormatOption,
    report: LintReport,
    effective_fail_on: LintFailOn,
    exit_code: int,
) -> None:
    if output_format is LintFormatOption.SARIF:
        _emit_safe_json(build_sarif_report(report, tool_version=CLI_VERSION))
        return
    if output_format is LintFormatOption.JSON:
        _emit_safe_json(
            {
                "command": "lint",
                "exit_code": exit_code,
                **report.to_wire_dict(fail_on=effective_fail_on),
            }
        )
        return
    _emit_lint_text(report, effective_fail_on)


def _execute_lint_command(
    paths: list[Path] | None,
    *,
    profile: SkillComplianceProfile,
    policy_args: tuple[
        tuple[str, ...],
        tuple[str, ...],
        tuple[str, ...],
        tuple[str, ...],
        tuple[str, ...],
    ],
    strict_links: bool,
    fail_on: LintFailOnOption,
    output_format: LintFormatOption,
    fix: bool,
    provider_schemas: bool,
) -> int:
    effective_fail_on: LintFailOn = "warning" if fail_on is LintFailOnOption.WARNING else "error"
    sel, ign, den, wrn, alw = policy_args
    policy_res = build_lint_policy(
        select=sel,
        ignore=ign,
        deny=den,
        warn=wrn,
        allow=alw,
        strict_links=strict_links,
        fail_on=effective_fail_on,
    )
    if isinstance(policy_res, Error):
        _emit_lint_error(output_format, policy_res.error)
        return int(policy_res.error.exit_code)
    target_paths = tuple(paths) if paths else (() if provider_schemas else (Path("."),))
    opts = LintOptions(
        profile=profile,
        policy=policy_res.ok,
        fix=fix,
        provider_schemas=provider_schemas,
    )
    report_res = run_lint(target_paths, options=opts)
    if isinstance(report_res, Error):
        _emit_lint_error(output_format, report_res.error)
        return int(report_res.error.exit_code)
    report = report_res.ok
    failed = report.should_fail(effective_fail_on)
    exit_code = int(ExitCode.VALIDATION) if failed else int(ExitCode.OK)
    _emit_lint_report(output_format, report, effective_fail_on, exit_code)
    return exit_code


@lint_app.command("lint")
def cmd_lint(
    paths: Annotated[
        list[Path] | None,
        typer.Argument(help="Files or directories to lint (skills, plugins, Markdown, specs)."),
    ] = None,
    profile: Annotated[
        SkillComplianceProfile,
        typer.Option(
            "--profile", help="Skill compliance profile: spec, portable, upload, artagon."
        ),
    ] = SkillComplianceProfile.PORTABLE,
    select: Annotated[
        list[str] | None,
        typer.Option("--select", help="Enable only matching rule IDs, aliases, or prefixes."),
    ] = None,
    ignore: Annotated[
        list[str] | None,
        typer.Option("--ignore", help="Suppress matching rule IDs, aliases, or prefixes."),
    ] = None,
    deny: Annotated[
        list[str] | None,
        typer.Option("--deny", help="Promote matching rules to ERROR severity."),
    ] = None,
    warn: Annotated[
        list[str] | None,
        typer.Option("--warn", help="Set matching rules to WARNING severity."),
    ] = None,
    allow: Annotated[
        list[str] | None,
        typer.Option("--allow", help="Suppress matching rules (overrides --deny/--strict-links)."),
    ] = None,
    strict_links: Annotated[
        bool,
        typer.Option("--strict-links", help="Alias for --deny link-missing,anchor-missing."),
    ] = False,
    fail_on: Annotated[
        LintFailOnOption,
        typer.Option("--fail-on", help="Fail exit threshold: error or warning."),
    ] = LintFailOnOption.ERROR,
    output_format: Annotated[
        LintFormatOption,
        typer.Option("--format", "-f", help="Output format: text, json, or sarif."),
    ] = LintFormatOption.TEXT,
    fix: Annotated[
        bool,
        typer.Option("--fix", help="Apply safe mechanical fixes (CRLF->LF, trailing whitespace)."),
    ] = False,
    provider_schemas: Annotated[
        bool,
        typer.Option(
            "--provider-schemas",
            help="Verify packaged 31/31 provider schemas offline and validate matching artifacts.",
        ),
    ] = False,
) -> None:
    """Lint skills, plugins, Markdown trees, and specs with AST links, SARIF, and offline schemas."""
    rc = _execute_lint_command(
        paths,
        profile=profile,
        policy_args=(
            tuple(select or ()),
            tuple(ignore or ()),
            tuple(deny or ()),
            tuple(warn or ()),
            tuple(allow or ()),
        ),
        strict_links=strict_links,
        fail_on=fail_on,
        output_format=output_format,
        fix=fix,
        provider_schemas=provider_schemas,
    )
    if rc != int(ExitCode.OK):
        raise typer.Exit(code=rc)


__all__ = [
    "LintFailOnOption",
    "LintFormatOption",
    "cmd_lint",
    "lint_app",
]
