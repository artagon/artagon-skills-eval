"""Lazy top-level `agent-gen compile` and `agent-gen check` commands."""

from __future__ import annotations

from collections.abc import Mapping
from functools import partial
from pathlib import Path
from typing import Annotated, Final

import typer

from artagon_agent_gen.cli.app import make_hardened_typer
from artagon_agent_gen.cli.commands._agent_ops import (
    build_cli_trust,
    ensure_confined_dir,
    load_and_compile_agents,
    split_existing_ancestor,
)
from artagon_agent_gen.cli.output import (
    OutputFormat,
    emit_agent_drift_text,
    emit_compile_text,
    emit_domain_error,
    emit_json,
    emit_raw_stdout,
)
from artagon_agent_gen.domain.config.drift import DriftReport
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.primitives import SafeRelPath
from artagon_agent_gen.ports.filesystem import ExistingFileSnapshot, WriteReport
from artagon_agent_gen.shell.bootstrap import AppContext, open_confined_root
from artagon_agent_gen.shell.mcp._agent_run import agent_scope, run_agent_compile, view_drift
from artagon_agent_gen.shell.mcp._change_report import change_payload, change_text
from artagon_agent_gen.shell.mcp._state_ledger import with_agent_orphans
from artagon_agent_gen.shell.targets._write_check import (
    artifact_expected_text,
    missing_artifact_drift,
)
from artagon_agent_gen.shell.targets.compiler import (
    CompileResult,
    check_compiled_bundle,
    write_compiled_bundle,
)

compile_app: Final[typer.Typer] = make_hardened_typer(
    name="compile",
    help_text="Compile a canonical v2 agent spec and write artifacts atomically.",
)
check_app: Final[typer.Typer] = make_hardened_typer(
    name="check",
    help_text="Check generated artifacts against disk with zero mutation (exit 10 on drift).",
)

_SpecArg = Annotated[
    str, typer.Argument(help="Spec path (.yaml, .yml, .json, .toml, .md, or .py[:fn]).")
]
_OutDirOpt = Annotated[
    Path, typer.Option("--output-dir", "-o", help="Root directory for generated artifacts.")
]
_TargetsOpt = Annotated[
    str | None, typer.Option("--targets", "-t", help="Comma-separated target subset.")
]
_SyncManifestsOpt = Annotated[
    bool, typer.Option("--sync-manifests", help="Selectively sync Claude/Copilot plugin manifests.")
]
_StrictProjOpt = Annotated[
    bool, typer.Option("--strict-projections", help="Fail on unacknowledged lossy projections.")
]
_AllowDslOpt = Annotated[
    bool, typer.Option("--allow-python-dsl", help="Authorize executing confined Python DSL specs.")
]
_AllowHooksOpt = Annotated[
    bool, typer.Option("--allow-bundled-hooks", help="Authorize emitting executable bundled hooks.")
]
_AllowStdioOpt = Annotated[
    bool, typer.Option("--allow-project-stdio-mcp", help="Authorize project-scope stdio MCP.")
]
_FormatOpt = Annotated[
    OutputFormat, typer.Option("--format", "-f", help="Output format: text or json.")
]
_DryRunOpt = Annotated[bool, typer.Option("--dry-run", help="Preview changes with zero writes.")]
_DiffOpt = Annotated[bool, typer.Option("--diff", help="Show redacted unified diffs.")]
_StatOpt = Annotated[bool, typer.Option("--stat", help="Summarize per-file change counts.")]
_PruneOpt = Annotated[
    bool, typer.Option("--prune", help="Remove unmodified ledger-owned orphan artifacts.")
]
_NoDiffOpt = Annotated[bool, typer.Option("--no-diff", help="Omit diff bodies from drift output.")]
type _Scope = frozenset[HarnessId] | None


def _write_compiled_to_dir(
    result: CompileResult,
    output_dir: Path,
    app_ctx: AppContext,
    expected_snapshots: Mapping[SafeRelPath, ExistingFileSnapshot] | None,
) -> WriteReport:
    ensure_confined_dir(output_dir, app_ctx)
    with open_confined_root(app_ctx, output_dir, writable=True) as root:
        report = write_compiled_bundle(
            result, root, app_ctx.fs, expected_snapshots=expected_snapshots
        )
    if report.error is not None:
        raise report.error
    return report


def _check_compiled_in_dir(
    result: CompileResult,
    output_dir: Path,
    app_ctx: AppContext,
    *,
    scope: _Scope = None,
    orphans: bool = False,
) -> DriftReport:
    if not output_dir.exists() and not output_dir.is_symlink():
        base_dir, _ = split_existing_ancestor(output_dir)
        with open_confined_root(app_ctx, base_dir, writable=False):
            pass
        return missing_artifact_drift(result.artifacts)
    with open_confined_root(app_ctx, output_dir, writable=False) as root:
        drift = check_compiled_bundle(result, root, app_ctx.fs)
        if orphans:
            drift = with_agent_orphans(drift, root, app_ctx.fs, result.artifacts, scope)
    return drift


@compile_app.command("compile")
def cmd_compile(
    ctx: typer.Context,
    spec: _SpecArg,
    output_dir: _OutDirOpt = Path("."),
    targets: _TargetsOpt = None,
    sync_manifests: _SyncManifestsOpt = False,
    strict_projections: _StrictProjOpt = False,
    allow_python_dsl: _AllowDslOpt = False,
    allow_bundled_hooks: _AllowHooksOpt = False,
    allow_project_stdio_mcp: _AllowStdioOpt = False,
    dry_run: _DryRunOpt = False,
    diff: _DiffOpt = False,
    stat: _StatOpt = False,
    prune: _PruneOpt = False,
    output_format: _FormatOpt = OutputFormat.TEXT,
) -> None:
    """Compile a canonical v2 agent spec and write artifacts atomically."""
    app_ctx, trust = build_cli_trust(
        ctx,
        allow_python_dsl=allow_python_dsl,
        allow_bundled_hooks=allow_bundled_hooks,
        allow_project_stdio_mcp=allow_project_stdio_mcp,
    )
    try:
        _, selected, result, snapshots = load_and_compile_agents(
            spec,
            targets=targets,
            output_dir=output_dir,
            sync_manifests=sync_manifests,
            strict_projections=strict_projections,
            app_ctx=app_ctx,
            trust=trust,
        )
        scope = agent_scope(selected)
        run = run_agent_compile(
            result.artifacts,
            output_dir,
            app_ctx,
            scope,
            check=partial(
                _check_compiled_in_dir, result, output_dir, app_ctx, scope=scope, orphans=prune
            ),
            write=partial(_write_compiled_to_dir, result, output_dir, app_ctx, snapshots),
            dry_run=dry_run,
            changes=diff or stat,
            prune=prune,
        )
    except DomainError as exc:
        emit_domain_error(output_format, "compile", exc)
        raise typer.Exit(code=int(exc.exit_code)) from None

    report = run.report
    expected = artifact_expected_text(result.artifacts)
    written = tuple(str(p) for p in report.written)
    unchanged = tuple(str(p) for p in report.unchanged)
    if output_format is OutputFormat.JSON:
        emit_json(
            {
                "ok": True,
                "command": "compile",
                "exit_code": int(ExitCode.OK),
                "artifacts": [art.to_summary_dict() for art in result.artifacts],
                "warnings": [warn.to_dict() for warn in result.warnings],
                "write_report": {
                    "written": list(written),
                    "unchanged": list(unchanged),
                    "failed_at": str(report.failed_at) if report.failed_at is not None else None,
                },
                **run.extra_payload(expected, diff=diff, stat=stat),
            }
        )
        return
    emit_compile_text("compile", result, written=written, unchanged=unchanged)
    emit_raw_stdout(run.extra_text(expected, diff=diff, stat=stat))


@check_app.command("check")
def cmd_check(
    ctx: typer.Context,
    spec: _SpecArg,
    output_dir: _OutDirOpt = Path("."),
    targets: _TargetsOpt = None,
    sync_manifests: _SyncManifestsOpt = False,
    strict_projections: _StrictProjOpt = False,
    allow_python_dsl: _AllowDslOpt = False,
    allow_bundled_hooks: _AllowHooksOpt = False,
    allow_project_stdio_mcp: _AllowStdioOpt = False,
    stat: _StatOpt = False,
    no_diff: _NoDiffOpt = False,
    output_format: _FormatOpt = OutputFormat.TEXT,
) -> None:
    """Check generated outputs against disk with zero mutation (exit 10 on drift)."""
    app_ctx, trust = build_cli_trust(
        ctx,
        allow_python_dsl=allow_python_dsl,
        allow_bundled_hooks=allow_bundled_hooks,
        allow_project_stdio_mcp=allow_project_stdio_mcp,
    )
    try:
        _, selected, result, _ = load_and_compile_agents(
            spec,
            targets=targets,
            output_dir=output_dir,
            sync_manifests=sync_manifests,
            strict_projections=strict_projections,
            app_ctx=app_ctx,
            trust=trust,
        )
        drift = _check_compiled_in_dir(
            result, output_dir, app_ctx, scope=agent_scope(selected), orphans=True
        )
    except DomainError as exc:
        emit_domain_error(output_format, "check", exc)
        raise typer.Exit(code=int(exc.exit_code)) from None

    expected = artifact_expected_text(result.artifacts)
    stat_json = change_payload(drift, expected, diff=False, stat=stat)
    stat_text = change_text(drift, expected, diff=False, stat=stat)
    shown = view_drift(drift, no_diff=no_diff)
    if drift.has_drift:
        if output_format is OutputFormat.JSON:
            emit_json(
                {
                    "ok": False,
                    "command": "check",
                    "exit_code": int(ExitCode.DRIFT),
                    "reason_code": ReasonCode.DRIFT_DETECTED.value,
                    "drifts": [entry.to_dict() for entry in shown.entries],
                    "warnings": [warn.to_dict() for warn in result.warnings],
                    **stat_json,
                }
            )
        else:
            emit_agent_drift_text(shown)
            emit_raw_stdout(stat_text)
        raise typer.Exit(code=int(ExitCode.DRIFT))

    if output_format is OutputFormat.JSON:
        emit_json(
            {
                "ok": True,
                "command": "check",
                "exit_code": int(ExitCode.OK),
                "drifts": [],
                "artifacts": [art.to_summary_dict() for art in result.artifacts],
                "warnings": [warn.to_dict() for warn in result.warnings],
                **stat_json,
            }
        )
        return
    emit_compile_text("check", result, unchanged=tuple(str(a.rel_path) for a in result.artifacts))
    emit_raw_stdout(stat_text)


__all__ = ["check_app", "compile_app"]
