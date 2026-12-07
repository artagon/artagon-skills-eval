"""Render skill suites in memory, compare exact bytes, and install changed artifacts."""

from __future__ import annotations

import stat
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import Final

from expression import Error, Ok
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import (
    EvalResult,
    IsolationTamperError,
    SchemaUsageError,
    SplitDataError,
)
from artagon_eval_core.domain.primitives import (
    RedactedJsonValue,
    RelativeRepoPath,
    static_redacted_literal,
)
from artagon_eval_core.domain.types import PersistentMap
from artagon_eval_core.runtime.redact import SecretVault

from .filesystem import ConfinedTree, UnsafePathError, open_tree
from .models import DriftEntry, EmittedArtifact, GenerationReceipt
from .quarantine import SplitIndex
from .render import render_suite
from .sources import (
    HoldoutContaminationSourceError,
    InvalidSplitSourceError,
    SourceError,
    load_sources,
)

__all__ = [
    "DriftEntry",
    "EmittedArtifact",
    "GenerationReceipt",
    "emit_skill_eval_artifacts",
    "generate_repo_skill_evals",
]

_SUITE_FILES: Final = frozenset(
    {
        "eval.yaml",
        "eval.holdout.yaml",
        "tasks.skillopt.json",
        "trigger_tests.yaml",
        "trigger_tests.holdout.yaml",
    }
)


def _guard[T](operation: Callable[[], EvalResult[T]]) -> EvalResult[T]:
    try:
        return operation()
    except UnsafePathError:
        return Error(
            IsolationTamperError(
                reason_code="unsafe_eval_path",
                message=static_redacted_literal(
                    "Generated eval paths must be confined regular files"
                ),
            )
        )
    except HoldoutContaminationSourceError:
        return Error(
            IsolationTamperError(
                reason_code="holdout_split_contaminated",
                message=static_redacted_literal("Evaluation data crosses quarantined splits"),
            )
        )
    except InvalidSplitSourceError:
        return Error(
            SplitDataError(
                reason_code="invalid_task_split",
                message=static_redacted_literal("Evaluation source declares an invalid split"),
            )
        )
    except SourceError as exc:
        return Error(
            SchemaUsageError(
                reason_code="invalid_eval_source", message=SecretVault().scrub(str(exc))
            )
        )
    except (OSError, ValueError):
        return Error(
            SchemaUsageError(
                reason_code="invalid_eval_source",
                message=static_redacted_literal(
                    "Cannot read, validate, or install a skill evaluation"
                ),
            )
        )


def _render(tree: ConfinedTree, skill: PurePath, project: str, index: SplitIndex) -> dict[str, str]:
    sources = load_sources(tree, skill / "evals", skill=skill.name, project=project)
    index.check(sources)
    return render_suite(skill.name, sources)


def emit_skill_eval_artifacts(skill_dir: Path) -> EvalResult[PersistentMap[RelativeRepoPath, str]]:
    """Read one skill and return artifact text keyed by paths relative to the skill."""
    path = skill_dir.absolute()

    def run() -> EvalResult[PersistentMap[RelativeRepoPath, str]]:
        with open_tree(path.parent) as tree:
            tree.require_directory(PurePath(path.name))
            files = _render(tree, PurePath(path.name), path.parent.parent.name, SplitIndex())
            return Ok(HashTrieMap(files))

    return _guard(run)


def _existing(tree: ConfinedTree, folder: PurePath) -> tuple[str, ...]:
    def regular_names(path: PurePath, accepted: Callable[[str], bool]) -> tuple[str, ...]:
        names: list[str] = []
        for name, mode in tree.entries(path):
            if stat.S_ISLNK(mode):
                raise UnsafePathError
            if stat.S_ISREG(mode) and accepted(name):
                names.append(name)
        return tuple(names)

    known = regular_names(folder, lambda name: name in _SUITE_FILES)
    tasks = tuple(
        "tasks/" + name
        for name in regular_names(folder / "tasks", lambda name: name.endswith(".yaml"))
    )
    return tuple(str(folder / path) for path in (*known, *tasks))


@dataclass(frozen=True, slots=True)
class _Comparison:
    path: str
    drift: DriftEntry | None
    replacement: bytes | None


def _compare(tree: ConfinedTree, path: str, content: str) -> _Comparison:
    current = tree.read_optional(PurePath(path))
    expected = content.encode("utf-8")
    if expected == current:
        return _Comparison(path, None, None)
    drift = DriftEntry(rel_path=path, kind="missing" if current is None else "modified")
    return _Comparison(path, drift, expected)


@dataclass(frozen=True, slots=True)
class _SkillPlan:
    has_sources: bool
    entries: tuple[_Comparison, ...]


def _plan_skill(tree: ConfinedTree, skill: PurePath, index: SplitIndex) -> _SkillPlan:
    project = (tree.root / skill).parent.parent.name
    artifacts = _render(tree, skill, project, index)
    planned = tuple(
        _compare(tree, str(skill / name), content) for name, content in sorted(artifacts.items())
    )
    wanted = {entry.path for entry in planned}
    extra: list[_Comparison] = []
    for path in sorted(set(_existing(tree, skill / "evals")) - wanted):
        extra.append(_Comparison(path, DriftEntry(rel_path=path, kind="unexpected"), None))
    return _SkillPlan(bool(artifacts), (*planned, *extra))


def _plan(tree: ConfinedTree, skills_dir: Path | None) -> tuple[_SkillPlan, ...]:
    indices: dict[PurePath, SplitIndex] = {}
    return tuple(
        _plan_skill(tree, skill, indices.setdefault(skill.parent, SplitIndex()))
        for skill in tree.discover(skills_dir)
    )


def _drift_error(drift: tuple[DriftEntry, ...]) -> SchemaUsageError:
    vault = SecretVault()
    paths = tuple(vault.scrub(entry.rel_path) for entry in sorted(drift, key=lambda d: d.rel_path))
    details: HashTrieMap[str, RedactedJsonValue] = HashTrieMap({"paths": paths})
    return SchemaUsageError(
        reason_code="generated_eval_drift",
        message=vault.scrub("Generated evaluation drift: " + ", ".join(str(p) for p in paths)),
        details=details,
    )


def _apply(
    tree: ConfinedTree,
    plans: tuple[_SkillPlan, ...],
    entries: tuple[_Comparison, ...],
    drift: tuple[DriftEntry, ...],
    *,
    check: bool,
) -> GenerationReceipt:
    written: list[str] = []
    unchanged: list[str] = []
    for entry in entries:
        if entry.drift is None:
            unchanged.append(entry.path)
        elif entry.replacement is not None:
            changed = tree.write(PurePath(entry.path), entry.replacement)
            (written if changed else unchanged).append(entry.path)
    return GenerationReceipt(
        repo_root=SecretVault().scrub(str(tree.root)),
        check_only=check,
        skills_processed=sum(p.has_sources for p in plans),
        files_written=tuple(sorted(written)),
        files_unchanged=tuple(sorted(unchanged)),
        drifted=drift,
        ok=all(d.kind != "unexpected" for d in drift),
    )


def generate_repo_skill_evals(
    repo_root: Path, *, skills_dir: Path | None = None, check: bool = False
) -> EvalResult[GenerationReceipt]:
    """Check without mutation or atomically install missing and modified artifacts."""

    def run() -> EvalResult[GenerationReceipt]:
        with open_tree(repo_root) as tree:
            plans = _plan(tree, skills_dir)
            entries = tuple(entry for plan in plans for entry in plan.entries)
            drift = tuple(entry.drift for entry in entries if entry.drift is not None)
            if check and drift:
                return Error(_drift_error(drift))
            return Ok(_apply(tree, plans, entries, drift, check=check))

    return _guard(run)
