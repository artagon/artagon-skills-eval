"""Pure CLI JSON payload and plain-line builders for `agent-gen skills` commands."""

from __future__ import annotations

from pathlib import Path

from artagon_agent_gen.domain.config.drift import DriftReport
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.skills.diagnostics import SkillValidationReport
from artagon_agent_gen.domain.skills.template import SkillBundle, SkillTemplate
from artagon_agent_gen.ports.filesystem import WriteReport
from artagon_agent_gen.shell.skills._common import SkillCompileResult
from artagon_agent_gen.shell.skills.archive import ArchiveFormat, ArchivePackResult


def parse_archive_format(raw: str) -> ArchiveFormat:
    """Validate and narrow a CLI --archive-format string to 'zip' or 'tar.gz'."""
    cleaned = raw.strip().lower()
    if cleaned == "zip":
        return "zip"
    if cleaned == "tar.gz":
        return "tar.gz"
    raise DomainError(
        "Unsupported archive format; expected 'zip' or 'tar.gz'",
        exit_code=ExitCode.VALIDATION,
        reason_code=ReasonCode.VALIDATION_FAILED,
    )


def validation_report_to_dict(report: SkillValidationReport) -> dict[str, object]:
    """Serialize a SkillValidationReport to a deterministic JSON-safe dictionary."""
    return {
        "profile": report.profile.value,
        "skill_name": report.skill_name,
        "error_count": report.error_count,
        "warning_count": report.warning_count,
        "info_count": report.info_count,
        "metrics": report.metrics.model_dump(mode="json"),
        "diagnostics": [diag.model_dump(mode="json") for diag in report.diagnostics],
    }


def _skill_extensions_present(skill: SkillTemplate) -> list[str]:
    present: list[str] = []
    if skill.claude_ext is not None:
        present.append("claude")
    if skill.copilot_ext is not None:
        present.append("copilot")
    if skill.kimi_ext is not None:
        present.append("kimi")
    return present


def build_validate_json(report: SkillValidationReport) -> dict[str, object]:
    """Build deterministic JSON envelope for `skills validate`."""
    code = ExitCode.OK if report.ok else ExitCode.VALIDATION
    return {
        "ok": report.ok,
        "command": "skills validate",
        "exit_code": int(code),
        **validation_report_to_dict(report),
    }


def build_compile_json(result: SkillCompileResult, report: WriteReport) -> dict[str, object]:
    """Build deterministic JSON envelope for `skills compile`."""
    return {
        "ok": True,
        "command": "skills compile",
        "exit_code": int(ExitCode.OK),
        **result.to_summary_dict(),
        "write_report": {
            "written": [str(p) for p in report.written],
            "unchanged": [str(p) for p in report.unchanged],
            "failed_at": str(report.failed_at) if report.failed_at is not None else None,
        },
    }


def build_check_json(result: SkillCompileResult, drift: DriftReport) -> dict[str, object]:
    """Build deterministic JSON envelope for `skills check` (clean or drift exit 10)."""
    if drift.has_drift:
        return {
            "ok": False,
            "command": "skills check",
            "exit_code": int(ExitCode.DRIFT),
            "reason_code": ReasonCode.DRIFT_DETECTED.value,
            "drifts": [entry.to_dict() for entry in drift.entries],
            "warnings": list(result.warnings),
        }
    return {
        "ok": True,
        "command": "skills check",
        "exit_code": int(ExitCode.OK),
        "drifts": [],
        **result.to_summary_dict(),
    }


def build_inspect_json(bundle: SkillBundle, result: SkillCompileResult) -> dict[str, object]:
    """Build deterministic JSON envelope for `skills inspect`."""
    skill_rows: list[dict[str, object]] = [
        {
            "name": str(skill.frontmatter.name),
            "description": skill.frontmatter.description,
            "targets": [t.value for t in skill.targets],
            "resource_count": len(skill.resources),
            "has_sidecar": skill.sidecar is not None,
            "extensions": _skill_extensions_present(skill),
        }
        for skill in bundle.skills
    ]
    return {
        "ok": True,
        "command": "skills inspect",
        "exit_code": int(ExitCode.OK),
        "bundle": str(bundle.name),
        "skills": skill_rows,
        "artifacts": [art.to_summary_dict() for art in result.artifacts],
        "warnings": list(result.warnings),
    }


def build_pack_json(output: Path, packed: ArchivePackResult) -> dict[str, object]:
    """Build deterministic JSON envelope for `skills pack`."""
    return {
        "ok": True,
        "command": "skills pack",
        "exit_code": int(ExitCode.OK),
        "output": str(output),
        **packed.to_summary_dict(),
    }


def format_compile_artifact_lines(
    result: SkillCompileResult,
    *,
    written: tuple[str, ...] = (),
    unchanged: tuple[str, ...] = (),
) -> tuple[str, ...]:
    """Build untrusted-safe plain lines for compile/check/inspect text rendering."""
    written_set, unchanged_set = set(written), set(unchanged)
    lines: list[str] = []
    for art in result.artifacts:
        rel = str(art.rel_path)
        state = (
            "written"
            if rel in written_set
            else ("unchanged" if rel in unchanged_set else "planned")
        )
        lines.append(f"  - [{state}] {rel} ({art.target.value}, {len(art.content)} B)")
    for warn in result.warnings:
        lines.append(f"  ! [warn] {warn}")
    return tuple(lines)


__all__ = [
    "build_check_json",
    "build_compile_json",
    "build_inspect_json",
    "build_pack_json",
    "build_validate_json",
    "format_compile_artifact_lines",
    "validation_report_to_dict",
]


def validation_lines(report: SkillValidationReport) -> tuple[str, ...]:
    state = "OK" if report.ok else "FAILED (exit 2)"
    lines = [
        f"[{state}] command=skills validate profile={report.profile.value} errors={report.error_count} warnings={report.warning_count}"
    ]
    for diag in report.diagnostics:
        loc = f":{diag.line}" if diag.line is not None else ""
        lines.append(f"  - [{diag.severity.value}] {diag.path}{loc} ({diag.code}): {diag.message}")
    return tuple(lines)


def validation_payload(reports: list[SkillValidationReport]) -> dict[str, object]:
    if len(reports) == 1:
        return build_validate_json(reports[0])
    ok = all(report.ok for report in reports)
    return {
        "command": "skills validate",
        "ok": ok,
        "exit_code": 0 if ok else 2,
        "reports": [build_validate_json(report) for report in reports],
    }
