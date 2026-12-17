"""Skill-directory lint orchestration combining validator, formatting, schemas, and `--fix`."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from artagon_agent_gen.domain.errors import DomainError
from artagon_agent_gen.domain.lint.formatting import scan_text_formatting
from artagon_agent_gen.domain.lint.models import (
    LintFinding,
    LintFixAction,
    LintTargetFamily,
)
from artagon_agent_gen.domain.lint.rules import skill_diagnostic_to_finding
from artagon_agent_gen.domain.primitives import SafeRelPath
from artagon_agent_gen.domain.result import AgentResult, Error, Ok, ok
from artagon_agent_gen.domain.skills.diagnostics import SkillComplianceProfile
from artagon_agent_gen.ports.filesystem import ReadRoot, WriteFilesystemPort
from artagon_agent_gen.shell.lint._dir_scan import (
    PLUGIN_MANIFEST_RELS,
    TargetScanOutcome,
    is_text_candidate,
    read_utf8_status,
)
from artagon_agent_gen.shell.lint._schema_matcher import validate_file_against_provider_schemas
from artagon_agent_gen.shell.lint._walk_helpers import (
    invalid_utf8_finding,
    join_lint_prefix,
    report_skipped_entries,
    walk_dir_under_root,
)
from artagon_agent_gen.shell.lint.fixer import apply_fixes_under_root
from artagon_agent_gen.shell.lint.provider_schemas import ProviderSchemaCatalog
from artagon_agent_gen.shell.skills.validator import validate_skill_dir


def is_skill_root(all_files: Sequence[SafeRelPath]) -> bool:
    """Return True when a directory contains top-level SKILL.md or skill.md."""
    return any("/" not in str(p) and str(p).casefold() == "skill.md" for p in all_files)


def is_plugin_root(all_files: Sequence[SafeRelPath]) -> bool:
    """Return True when a directory contains a recognized plugin manifest."""
    return bool({str(p) for p in all_files} & PLUGIN_MANIFEST_RELS)


def _scan_one_skill_file(
    read_root: ReadRoot,
    rel: SafeRelPath,
    path_prefix: str,
    catalog: ProviderSchemaCatalog | None,
    fs: WriteFilesystemPort,
    out: list[LintFinding],
) -> AgentResult[int]:
    rel_str = str(rel)
    if not is_text_candidate(rel_str):
        return ok(0)
    status_res = read_utf8_status(read_root, rel, fs)
    match status_res:
        case Error(error=err):
            return Error(err)
        case Ok(ok=status):
            pass
    display = join_lint_prefix(path_prefix, rel_str)
    if status.invalid_utf8:
        out.append(invalid_utf8_finding(display, LintTargetFamily.SKILL))
        return ok(0)
    if status.text is None:
        return ok(0)
    out.extend(scan_text_formatting(status.text, path=display, family=LintTargetFamily.SKILL))
    if catalog is not None:
        out.extend(
            validate_file_against_provider_schemas(
                catalog, display, status.text, family=LintTargetFamily.SKILL
            )
        )
    return ok(1)


def _scan_skill_formatting_and_schemas(
    skill_dir: Path,
    all_files: Sequence[SafeRelPath],
    path_prefix: str,
    catalog: ProviderSchemaCatalog | None,
    fs: WriteFilesystemPort,
) -> AgentResult[tuple[tuple[LintFinding, ...], int]]:
    opened = fs.open_read_root(skill_dir)
    match opened:
        case Error(error=err):
            return Error(err)
        case Ok(ok=read_root):
            pass
    out: list[LintFinding] = []
    examined = 0
    try:
        for rel in all_files:
            res = _scan_one_skill_file(read_root, rel, path_prefix, catalog, fs, out)
            if isinstance(res, Error):
                return res
            examined += res.ok
    finally:
        fs.close_root(read_root)
    return ok((tuple(out), examined))


def _maybe_fix_skill_dir(
    skill_dir: Path,
    all_files: Sequence[SafeRelPath],
    path_prefix: str,
    fix: bool,
    fs: WriteFilesystemPort,
) -> AgentResult[tuple[LintFixAction, ...]]:
    if not fix:
        return ok(())
    targets = [
        (rel, join_lint_prefix(path_prefix, str(rel)))
        for rel in all_files
        if is_text_candidate(str(rel))
    ]
    return apply_fixes_under_root(skill_dir, targets, fs=fs)


def lint_skill_directory(
    skill_dir: Path,
    *,
    path_prefix: str,
    profile: SkillComplianceProfile,
    fix: bool,
    catalog: ProviderSchemaCatalog | None,
    fs: WriteFilesystemPort,
) -> AgentResult[TargetScanOutcome]:
    """Lint a confined skill directory combining validator, formatting, and provider schemas."""
    walked = walk_dir_under_root(skill_dir, fs)
    if isinstance(walked, Error):
        return Error(walked.error)
    all_files = walked.ok.files
    skip_res = report_skipped_entries(
        walked.ok.skipped,
        path_prefix=path_prefix,
        family_for_path=lambda _p: LintTargetFamily.SKILL,
    )
    if isinstance(skip_res, Error):
        return Error(skip_res.error)
    fix_res = _maybe_fix_skill_dir(skill_dir, all_files, path_prefix, fix, fs)
    if isinstance(fix_res, Error):
        return Error(fix_res.error)
    try:
        report = validate_skill_dir(skill_dir, profile=profile)
    except DomainError as exc:
        return Error(exc)
    findings = [
        *skip_res.ok,
        *(
            skill_diagnostic_to_finding(
                diag.evolve(path=join_lint_prefix(path_prefix, diag.path)),
                family=LintTargetFamily.SKILL,
            )
            for diag in report.diagnostics
        ),
    ]
    extra_res = _scan_skill_formatting_and_schemas(skill_dir, all_files, path_prefix, catalog, fs)
    if isinstance(extra_res, Error):
        return Error(extra_res.error)
    extra_findings, examined = extra_res.ok
    findings.extend(extra_findings)
    return ok(
        TargetScanOutcome(
            findings=tuple(findings),
            fixes=fix_res.ok,
            files_scanned=examined,
            families=frozenset({LintTargetFamily.SKILL}),
        )
    )


__all__ = [
    "is_plugin_root",
    "is_skill_root",
    "lint_skill_directory",
]
