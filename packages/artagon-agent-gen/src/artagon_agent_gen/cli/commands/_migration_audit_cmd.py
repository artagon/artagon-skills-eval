"""`agent-gen validate --migration-audit <dir>` rendering (text summary + JSON report)."""

from __future__ import annotations

from pathlib import Path

import typer

from artagon_agent_gen.cli.output import (
    OutputFormat,
    emit_domain_error,
    emit_json,
    escape_markup,
    make_stdout_console,
)
from artagon_agent_gen.domain.errors import DomainError, ExitCode
from artagon_agent_gen.shell.loaders._migration_audit import (
    MigrationAuditReport,
    run_migration_audit,
)


def _emit_audit_text(report: MigrationAuditReport) -> None:
    console = make_stdout_console()
    status = "clean" if report.clean else "findings"
    console.print(
        f"migration-audit: {status} (scanned={report.scanned_files}, "
        f"legacy_py={len(report.legacy_python_specs)}, yaml={len(report.yaml_findings)}, "
        f"skipped_symlinks={report.skipped_symlinks})"
    )
    for rel in report.legacy_python_specs:
        console.print(f"  legacy-python-spec {escape_markup(rel)}")
    for item in report.yaml_findings:
        loc = f"{item.source}:{item.line}:{item.column}"
        console.print(f"  {item.kind} {escape_markup(loc)} {escape_markup(item.message)}")


def run_migration_audit_command(audit_dir: Path, output_format: OutputFormat) -> None:
    """Run the read-only audit and always exit: 0 when clean, 2 on findings, else error code."""
    try:
        report = run_migration_audit(audit_dir)
    except DomainError as exc:
        emit_domain_error(output_format, "validate", exc)
        raise typer.Exit(code=int(exc.exit_code)) from None
    code = ExitCode.OK if report.clean else ExitCode.VALIDATION
    if output_format is OutputFormat.JSON:
        emit_json(
            {
                "ok": report.clean,
                "command": "validate",
                "exit_code": int(code),
                "migration_audit": report.to_dict(),
            }
        )
    else:
        _emit_audit_text(report)
    raise typer.Exit(code=int(code))


__all__ = ["run_migration_audit_command"]
