"""Unified `agent-gen lint` runner orchestrating auto-detection, LinkGraph, schemas, and `--fix`."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.lint.models import (
    LintFinding,
    LintFixAction,
    LintPolicy,
    LintReport,
    LintTargetFamily,
)
from artagon_agent_gen.domain.lint.rules import apply_lint_policy
from artagon_agent_gen.domain.primitives import SafeRelPath
from artagon_agent_gen.domain.result import AgentResult, Error, Ok, ok
from artagon_agent_gen.domain.skills.diagnostics import SkillComplianceProfile
from artagon_agent_gen.ports.filesystem import WriteFilesystemPort
from artagon_agent_gen.shell._fs_walk import SkippedEntry
from artagon_agent_gen.shell.fs_result import ResultFilesystemAdapter
from artagon_agent_gen.shell.lint._dir_scan import (
    TargetScanOutcome,
    classify_file_family,
    is_text_candidate,
    lint_single_file,
)
from artagon_agent_gen.shell.lint._skill_scan import (
    is_plugin_root,
    is_skill_root,
    lint_skill_directory,
)
from artagon_agent_gen.shell.lint._tree_scan import scan_non_skill_tree
from artagon_agent_gen.shell.lint._walk_helpers import (
    report_skipped_entries,
    walk_dir_under_root,
)
from artagon_agent_gen.shell.lint.fixer import apply_fixes_under_root
from artagon_agent_gen.shell.lint.provider_schemas import (
    ProviderSchemaCatalog,
    load_provider_schema_catalog,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class LintOptions:
    """Immutable configuration options for one unified `agent-gen lint` run."""

    profile: SkillComplianceProfile = SkillComplianceProfile.PORTABLE
    policy: LintPolicy = field(default_factory=LintPolicy)
    fix: bool = False
    provider_schemas: bool = False
    schemas_dir: Path | None = None


def _find_nested_skill_dirs(all_files: Sequence[SafeRelPath]) -> tuple[str, ...]:
    candidates = sorted(
        {
            PurePosixPath(str(rel)).parent.as_posix()
            for rel in all_files
            if "/" in str(rel) and PurePosixPath(str(rel)).name.casefold() == "skill.md"
        }
    )
    top_dirs: list[str] = []
    for cand in candidates:
        if not any(cand.startswith(f"{parent}/") for parent in top_dirs):
            top_dirs.append(cand)
    return tuple(top_dirs)


def _belongs_to_nested_skill(rel_str: str, skill_dirs: Sequence[str]) -> bool:
    return any(rel_str == sdir or rel_str.startswith(f"{sdir}/") for sdir in skill_dirs)


def _lint_nested_skills(
    root_dir: Path,
    nested_skills: Sequence[str],
    options: LintOptions,
    catalog: ProviderSchemaCatalog | None,
    fs: WriteFilesystemPort,
) -> AgentResult[TargetScanOutcome]:
    findings: list[LintFinding] = []
    fixes: list[LintFixAction] = []
    families: set[LintTargetFamily] = set()
    files_scanned = 0
    for sdir in nested_skills:
        res = lint_skill_directory(
            root_dir / sdir,
            path_prefix=sdir,
            profile=options.profile,
            fix=options.fix,
            catalog=catalog,
            fs=fs,
        )
        match res:
            case Error(error=err):
                return Error(err)
            case Ok(ok=outcome):
                findings.extend(outcome.findings)
                fixes.extend(outcome.fixes)
                files_scanned += outcome.files_scanned
                families.update(outcome.families)
    return ok(
        TargetScanOutcome(
            findings=tuple(findings),
            fixes=tuple(fixes),
            files_scanned=files_scanned,
            families=frozenset(families),
        )
    )


def _maybe_fix_non_skill(
    root_dir: Path,
    non_skill: Sequence[SafeRelPath],
    fix: bool,
    fs: WriteFilesystemPort,
) -> AgentResult[tuple[LintFixAction, ...]]:
    if not fix or not non_skill:
        return ok(())
    fix_targets = [(rel, str(rel)) for rel in non_skill if is_text_candidate(str(rel))]
    return apply_fixes_under_root(root_dir, fix_targets, fs=fs)


def _lint_non_skill_portion(
    root_dir: Path,
    all_files: Sequence[SafeRelPath],
    non_skill_skipped: Sequence[SkippedEntry],
    nested_skills: Sequence[str],
    nested_out: TargetScanOutcome,
    options: LintOptions,
    catalog: ProviderSchemaCatalog | None,
    fs: WriteFilesystemPort,
) -> AgentResult[TargetScanOutcome]:
    skip_res = report_skipped_entries(
        non_skill_skipped,
        family_for_path=classify_file_family,
    )
    if isinstance(skip_res, Error):
        return Error(skip_res.error)
    non_skill = tuple(
        rel for rel in all_files if not _belongs_to_nested_skill(str(rel), nested_skills)
    )
    fix_res = _maybe_fix_non_skill(root_dir, non_skill, options.fix, fs)
    if isinstance(fix_res, Error):
        return Error(fix_res.error)
    tree_res = scan_non_skill_tree(
        root_dir, non_skill, frozenset(str(rel) for rel in all_files), catalog, fs
    )
    if isinstance(tree_res, Error):
        return Error(tree_res.error)
    tree_findings, tree_families, tree_examined = tree_res.ok
    root_families = nested_out.families | tree_families
    if is_plugin_root(all_files):
        root_families = root_families | frozenset({LintTargetFamily.PLUGIN})
    return ok(
        TargetScanOutcome(
            findings=(*nested_out.findings, *skip_res.ok, *tree_findings),
            fixes=(*nested_out.fixes, *fix_res.ok),
            files_scanned=nested_out.files_scanned + tree_examined,
            families=root_families,
        )
    )


def _lint_directory(
    root_dir: Path,
    *,
    options: LintOptions,
    catalog: ProviderSchemaCatalog | None,
    fs: WriteFilesystemPort,
) -> AgentResult[TargetScanOutcome]:
    walked = walk_dir_under_root(root_dir, fs)
    if isinstance(walked, Error):
        return Error(walked.error)
    all_files = walked.ok.files
    all_skipped = walked.ok.skipped
    if is_skill_root(all_files):
        return lint_skill_directory(
            root_dir,
            path_prefix="",
            profile=options.profile,
            fix=options.fix,
            catalog=catalog,
            fs=fs,
        )
    nested_skills = _find_nested_skill_dirs(all_files)
    non_skill_skipped = tuple(
        entry
        for entry in all_skipped
        if not _belongs_to_nested_skill(str(entry.rel_path), nested_skills)
    )
    nested_res = _lint_nested_skills(root_dir, nested_skills, options, catalog, fs)
    match nested_res:
        case Error(error=err):
            return Error(err)
        case Ok(ok=nested_out):
            return _lint_non_skill_portion(
                root_dir,
                all_files,
                non_skill_skipped,
                nested_skills,
                nested_out,
                options,
                catalog,
                fs,
            )


def _lint_one_target(
    target: Path,
    *,
    options: LintOptions,
    catalog: ProviderSchemaCatalog | None,
    fs: WriteFilesystemPort,
) -> AgentResult[TargetScanOutcome]:
    if target.is_symlink():
        return Error(
            DomainError(
                "Lint target path must not be a symlink",
                exit_code=ExitCode.PATH_SAFETY,
                reason_code=ReasonCode.SYMLINK_REJECTED,
            )
        )
    if target.is_dir():
        return _lint_directory(target, options=options, catalog=catalog, fs=fs)
    if target.is_file():
        return lint_single_file(target, fix=options.fix, catalog=catalog, fs=fs)
    return Error(
        DomainError(
            "Requested lint target path does not exist",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.IO_CONFIG_ERROR,
        )
    )


def _load_optional_catalog(
    opts: LintOptions,
) -> AgentResult[tuple[ProviderSchemaCatalog | None, int]]:
    if not opts.provider_schemas:
        return ok((None, 0))
    cat_res = load_provider_schema_catalog(opts.schemas_dir)
    match cat_res:
        case Ok(ok=loaded):
            return ok((loaded, loaded.schema_count))
        case Error(error=err):
            return Error(err)


def run_lint(
    paths: Sequence[Path],
    *,
    options: LintOptions | None = None,
    fs: WriteFilesystemPort | None = None,
) -> AgentResult[LintReport]:
    """Execute unified `agent-gen lint` across one or more paths and/or packaged schemas."""
    opts = LintOptions() if options is None else options
    adapter: WriteFilesystemPort = ResultFilesystemAdapter() if fs is None else fs
    raw_findings: list[LintFinding] = []
    all_fixes: list[LintFixAction] = []
    families: set[LintTargetFamily] = set()
    files_scanned = 0
    cat_res = _load_optional_catalog(opts)
    if isinstance(cat_res, Error):
        return Error(cat_res.error)
    catalog, schemas_verified = cat_res.ok

    for target in paths:
        res = _lint_one_target(target, options=opts, catalog=catalog, fs=adapter)
        match res:
            case Error(error=err):
                return Error(err)
            case Ok(ok=outcome):
                raw_findings.extend(outcome.findings)
                all_fixes.extend(outcome.fixes)
                files_scanned += outcome.files_scanned
                families.update(outcome.families)

    filtered = apply_lint_policy(raw_findings, opts.policy)
    return ok(
        LintReport(
            findings=filtered,
            fixes=tuple(all_fixes),
            files_scanned=files_scanned,
            schemas_verified=schemas_verified,
            families=tuple(sorted(families, key=lambda f: f.value)),
        )
    )


__all__ = ["LintOptions", "run_lint"]
