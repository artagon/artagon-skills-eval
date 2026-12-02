"""Read-only promoted skill-eval result validator for `skill-eval validate-results`."""

from __future__ import annotations

from pathlib import Path

from expression import Error, Ok

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_core.shell.custody_fs import PosixFilesystemPort, tamper
from artagon_eval_skills.cli._legacy_results import audit_legacy_manifests
from artagon_eval_skills.contracts._common import schema_error
from artagon_eval_skills.contracts.overlays import SkillRepoOverlays, load_skill_repo_overlays
from artagon_eval_skills.contracts.results import load_skill_eval_result

__all__ = ["ResultValidationReceipt", "validate_repo_results"]


class ResultValidationReceipt(FrozenModel):
    """Frozen summary emitted by `skill-eval validate-results`."""

    checked: int
    summaries_checked: int
    eligible_count: int
    legacy_manifests_checked: int
    legacy_audited_checked: int


def _resolve_root(repo_root: Path) -> EvalResult[Path]:
    try:
        resolved = repo_root.resolve(strict=True)
    except OSError:
        return Error(schema_error("repo_root_missing"))
    if not resolved.is_dir():
        return Error(schema_error("repo_root_missing"))
    return Ok(resolved)


def _confine_result_file(fs: PosixFilesystemPort, root: Path, raw_path: Path) -> EvalResult[Path]:
    try:
        relative = raw_path.relative_to(root) if raw_path.is_absolute() else raw_path
    except ValueError:
        return Error(tamper("result_path_outside_repo"))
    resolved = fs.resolve_contained(root, relative.as_posix())
    if isinstance(resolved, Error):
        return resolved
    if not resolved.ok.is_file():
        return Error(schema_error("result_file_missing"))
    return resolved


def _discover_all(fs: PosixFilesystemPort, root: Path) -> EvalResult[tuple[Path, ...]]:
    candidates = sorted(
        {
            *root.glob("plugins/*/evals/results/*.json"),
            *root.glob("evals/results/*.json"),
        }
    )
    if not candidates:
        return Error(schema_error("no_eval_results_found"))
    confined: list[Path] = []
    for candidate in candidates:
        checked = _confine_result_file(fs, root, candidate)
        if isinstance(checked, Error):
            return Error(checked.error)
        confined.append(checked.ok)
    return Ok(tuple(confined))


def _discover_targets(
    fs: PosixFilesystemPort,
    root: Path,
    *,
    all_results: bool,
    result_path: Path | None,
) -> EvalResult[tuple[Path, ...]]:
    if all_results:
        return _discover_all(fs, root)
    if result_path is None:
        return Error(schema_error("invalid_results_target"))
    return _confine_result_file(fs, root, result_path).map(lambda path: (path,))


def _validate_all(
    fs: PosixFilesystemPort,
    root: Path,
    overlays: SkillRepoOverlays,
    paths: tuple[Path, ...],
) -> EvalResult[ResultValidationReceipt]:
    audited_pair = audit_legacy_manifests(fs, root, paths)
    if isinstance(audited_pair, Error):
        return Error(audited_pair.error)
    manifests, audited = audited_pair.ok
    summaries = 0
    eligible = 0
    legacy_manifests = 0
    legacy_audited = 0
    inventory = overlays.inventory.to_optional()
    for path in paths:
        if path in manifests:
            legacy_manifests += 1
            continue
        if path in audited:
            legacy_audited += 1
            continue
        loaded = load_skill_eval_result(path, rubric=overlays.rubric, inventory=inventory)
        if isinstance(loaded, Error):
            return Error(loaded.error)
        summaries += 1
        if loaded.ok.eligible_for_scoring:
            eligible += 1
    return Ok(
        ResultValidationReceipt(
            checked=len(paths),
            summaries_checked=summaries,
            eligible_count=eligible,
            legacy_manifests_checked=legacy_manifests,
            legacy_audited_checked=legacy_audited,
        )
    )


def validate_repo_results(
    repo_root: Path,
    *,
    all_results: bool,
    result_path: Path | None,
) -> EvalResult[ResultValidationReceipt]:
    """Validate one explicit result file or all promoted result files in a target repository."""
    fs = PosixFilesystemPort()
    return _resolve_root(repo_root).bind(
        lambda root: load_skill_repo_overlays(root).bind(
            lambda overlays: _discover_targets(
                fs, root, all_results=all_results, result_path=result_path
            ).bind(lambda paths: _validate_all(fs, root, overlays, paths))
        )
    )
