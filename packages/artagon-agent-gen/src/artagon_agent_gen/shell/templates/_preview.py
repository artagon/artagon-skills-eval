"""Read-only summaries shared by the skill and plugin commands."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from artagon_agent_gen.domain.config.drift import DriftReport
from artagon_agent_gen.domain.errors import ExitCode, ReasonCode
from artagon_agent_gen.ports.filesystem import WriteReport
from artagon_agent_gen.shell.bootstrap import AppContext
from artagon_agent_gen.shell.templates._common import TemplateCompileResult
from artagon_agent_gen.shell.templates._io import check_template_artifacts_in_dir
from artagon_agent_gen.shims.terminal_safe import sanitize_terminal_text


def select_diff(report: DriftReport, *, show: bool) -> DriftReport:
    if show:
        return report
    return DriftReport(entries=tuple(replace(entry, diff=None) for entry in report.entries))


def drift_stat(report: DriftReport) -> dict[str, int]:
    return dict(sorted(Counter(entry.kind.value for entry in report.entries).items()))


def preview_lines(report: DriftReport, *, stat: bool, diff: bool) -> tuple[str, ...]:
    lines: list[str] = []
    if stat:
        lines.append(f"{len(report.entries)} changed files {drift_stat(report)}")
    if diff:
        for entry in report.entries:
            lines.append(f"{entry.kind.value} {sanitize_terminal_text(str(entry.rel_path))}")
            if entry.diff:
                lines.extend(sanitize_terminal_text(line) for line in entry.diff.splitlines())
    return tuple(lines)


def _projection_drift(
    operation: str,
    result: TemplateCompileResult,
    path: Path,
    ctx: AppContext,
    *,
    preview: bool,
    diff: bool,
) -> DriftReport:
    if preview or operation == "check":
        return select_diff(check_template_artifacts_in_dir(result.artifacts, path, ctx), show=diff)
    return DriftReport()


@dataclass(frozen=True, slots=True)
class ProjectionOutcome:
    payload: dict[str, object]
    drift: DriftReport
    code: ExitCode
    report: WriteReport


def artifact_lines(
    command: str, result: TemplateCompileResult, report: WriteReport
) -> tuple[str, ...]:
    written, unchanged = set(report.written), set(report.unchanged)
    lines = [
        f"[OK] command={command} artifacts={len(result.artifacts)} written={len(written)} unchanged={len(unchanged)} warnings={len(result.warnings)}"
    ]
    for art in result.artifacts:
        state = (
            "written"
            if art.rel_path in written
            else "unchanged"
            if art.rel_path in unchanged
            else "planned"
        )
        lines.append(f"  - [{state}] {art.rel_path} ({art.surface}, {len(art.content)} B)")
    lines.extend(f"  ! [warn] {warn}" for warn in result.warnings)
    return tuple(sanitize_terminal_text(line) for line in lines)


def _write_outcome(
    operation: str,
    result: TemplateCompileResult,
    drift: DriftReport,
    dry_run: bool,
    write: Callable[[], WriteReport],
) -> WriteReport:
    if operation == "check" and not drift.has_drift:
        return WriteReport(unchanged=tuple(art.rel_path for art in result.artifacts))
    if operation == "compile" and not dry_run:
        return write()
    return WriteReport()


def project_output(
    command: str,
    result: TemplateCompileResult,
    path: Path,
    ctx: AppContext,
    *,
    dry_run: bool,
    diff: bool,
    stat: bool,
    summary: dict[str, object],
    write: Callable[[], WriteReport],
) -> ProjectionOutcome:
    operation = command.split()[-1]
    drift = _projection_drift(
        operation, result, path, ctx, preview=any((dry_run, diff, stat)), diff=diff
    )
    code = drift.exit_code if operation == "check" else ExitCode.OK
    payload: dict[str, object] = {
        "command": command,
        "ok": code == ExitCode.OK,
        "exit_code": int(code),
        **summary,
    }
    report = _write_outcome(operation, result, drift, dry_run, write)
    if operation == "compile":
        payload["write_report"] = {
            "written": list(report.written),
            "unchanged": list(report.unchanged),
            "failed_at": None,
        }
    if operation == "validate":
        payload["artifact_count"] = len(result.artifacts)
    if operation == "check" or any((dry_run, diff)):
        payload["drifts"] = [entry.to_dict() for entry in drift.entries]
    if code == ExitCode.DRIFT:
        payload["reason_code"] = ReasonCode.DRIFT_DETECTED.value
    return ProjectionOutcome(payload, drift, code, report)
