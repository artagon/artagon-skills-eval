"""GEPA-style search: sandbox policy, core Pareto selection, unapplied patch, and JCS receipt."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from expression import NOTHING, Error, Ok, Option, Some
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult, IsolationTamperError
from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.pareto import (
    CandidateSelector,
    FrontierSelector,
    LexicographicPolicy,
    ParetoCandidate,
    ParetoFrontierSnapshot,
    SelectionPolicy,
    build_pareto_frontier,
    make_candidate_sha256,
    select_with_policy,
)
from artagon_eval_core.domain.primitives import NonNegInt, static_redacted_literal
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_core.plugins.contracts import (
    AdapterRuntimeDeps,
    OptimizerReceipt,
    OptimizerRequest,
)
from artagon_eval_core.runtime.patch import render_unified_skill_patch, stage_promotion_patch
from artagon_eval_dspy.dspy_module import (
    CandidateEvaluator,
    CandidateProposer,
    CandidateScores,
    PromptProgram,
    SkillDocument,
    parse_skill_md,
    validate_candidate,
)
from artagon_eval_dspy.evaluation import OBJECTIVES
from artagon_eval_dspy.quarantine import QuarantinedDatasetView
from artagon_eval_dspy.receipts import RECEIPT_FILENAME, receipt_json, write_receipt

__all__ = [
    "DEFAULT_POLICY",
    "PATCH_FILENAME",
    "RECEIPT_FILENAME",
    "RunnerComponents",
    "enforce_sandbox_policy",
    "run_gepa_search",
]

PATCH_FILENAME: Final[str] = "candidate.patch"
DEFAULT_POLICY: Final[LexicographicPolicy] = LexicographicPolicy(objective_order=OBJECTIVES)


@dataclass(frozen=True, slots=True)
class RunnerComponents:
    """Injectable proposer, evaluator, and Pareto strategy (offline fakes in tests)."""

    proposer: CandidateProposer
    evaluator: CandidateEvaluator
    policy: SelectionPolicy = DEFAULT_POLICY
    selector: CandidateSelector[SelectionPolicy] = field(default_factory=FrontierSelector)


class _Scored(FrozenModel):
    candidate: ParetoCandidate
    document: NullableOption[SkillDocument] = NOTHING


class _SearchResult(FrozenModel):
    snapshot: ParetoFrontierSnapshot
    winner: NullableOption[SkillDocument] = NOTHING


def enforce_sandbox_policy(request: OptimizerRequest) -> EvalResult[None]:
    """Unsandboxed candidate execution requires an explicit opt-in (IsolationTamperError, 5)."""
    if request.os_sandbox_active or request.allow_unsandboxed_candidates:
        return Ok(None)
    return Error(
        IsolationTamperError(
            reason_code="unsandboxed_candidates_disallowed",
            message=static_redacted_literal(
                "Candidate evaluation requires an OS sandbox or explicit unsandboxed opt-in"
            ),
        )
    )


def _repo_root(request: OptimizerRequest) -> Path:
    # ConfinedScratchPath is proven to be <repo_root>/scratch/skill-eval/<run_id>.
    return request.run_dir.path.parents[2]


def _prepare_run_dir(request: OptimizerRequest, deps: AdapterRuntimeDeps) -> EvalResult[Path]:
    root = _repo_root(request)
    return deps.fs.confine_scratch_dir(root, request.run_dir.path, create=True).map(
        lambda confined: confined.path
    )


def _load_seed(request: OptimizerRequest, deps: AdapterRuntimeDeps) -> EvalResult[PromptProgram]:
    rel = f"{request.skill_rel_dir}/SKILL.md"
    return (
        deps.fs.resolve_contained(_repo_root(request), rel)
        .bind(lambda path: deps.fs.read_regular_utf8(path))
        .bind(lambda text: parse_skill_md(text))
        .map(lambda seed: PromptProgram(seed=seed, skill_md_rel=rel))
    )


def _scored(index: int, document: SkillDocument, scores: CandidateScores) -> _Scored:
    candidate = ParetoCandidate(
        candidate_index=index,
        candidate_sha256=make_candidate_sha256(document.render()),
        scores=scores.scores,
    )
    return _Scored(candidate=candidate, document=Some(document))


def _rejected(index: int, text: str) -> _Scored:
    zeros = HashTrieMap({name: 0.0 for name in OBJECTIVES})
    candidate = ParetoCandidate(
        candidate_index=index,
        candidate_sha256=make_candidate_sha256(text),
        scores=zeros,
        tier0_passed=False,
    )
    return _Scored(candidate=candidate)


def _score_one(
    program: PromptProgram,
    view: QuarantinedDatasetView,
    evaluator: CandidateEvaluator,
    index: int,
    text: str,
) -> EvalResult[_Scored]:
    validated = validate_candidate(program.seed, text)
    if isinstance(validated, Error) or validated.ok.render() == program.seed.render():
        return Ok(_rejected(index, text))
    document = validated.ok
    return evaluator.evaluate(program, document, view).map(
        lambda scores: _scored(index, document, scores)
    )


def _score_all(
    program: PromptProgram,
    view: QuarantinedDatasetView,
    evaluator: CandidateEvaluator,
    proposals: tuple[str, ...],
) -> EvalResult[tuple[_Scored, ...]]:
    scored: tuple[_Scored, ...] = ()
    for index, text in enumerate(proposals, start=1):
        result = _score_one(program, view, evaluator, index, text)
        if isinstance(result, Error):
            return Error(result.error)
        scored = (*scored, result.ok)
    return Ok(scored)


def _winner(pool: tuple[_Scored, ...], selected: Option[ParetoCandidate]) -> Option[SkillDocument]:
    match selected:
        case Some(choice) if choice.candidate_index != 0:
            found = (
                s.document for s in pool if s.candidate.candidate_index == choice.candidate_index
            )
            return next(found, NOTHING)
        case _:
            return NOTHING


def _select(components: RunnerComponents, pool: tuple[_Scored, ...]) -> EvalResult[_SearchResult]:
    candidates = tuple(s.candidate for s in pool)
    return build_pareto_frontier(candidates, components.policy).bind(
        lambda snapshot: select_with_policy(components.selector, candidates, components.policy).map(
            lambda selected: _SearchResult(snapshot=snapshot, winner=_winner(pool, selected))
        )
    )


def _search(
    program: PromptProgram, view: QuarantinedDatasetView, components: RunnerComponents
) -> EvalResult[_SearchResult]:
    def with_seed(seed_scores: CandidateScores) -> EvalResult[_SearchResult]:
        seed = _scored(0, program.seed, seed_scores)

        def select(scored: tuple[_Scored, ...]) -> EvalResult[_SearchResult]:
            return _select(components, (seed, *scored))

        return (
            components.proposer.propose(program, view, seed_scores)
            .bind(lambda texts: _score_all(program, view, components.evaluator, texts))
            .bind(select)
        )

    return components.evaluator.evaluate(program, program.seed, view).bind(with_seed)


def _stage_patch(
    request: OptimizerRequest,
    deps: AdapterRuntimeDeps,
    program: PromptProgram,
    winner: SkillDocument,
) -> EvalResult[str]:
    root = _repo_root(request)
    before, after = program.seed.render(), winner.render()
    return (
        render_unified_skill_patch(deps.fs, root, program.skill_md_rel, before, after)
        .bind(
            lambda patch: stage_promotion_patch(
                deps.fs, root, request.run_dir, patch, filename=PATCH_FILENAME
            )
        )
        .map(lambda path: path.relative_to(root).as_posix())
    )


def _optional_patch(
    request: OptimizerRequest,
    deps: AdapterRuntimeDeps,
    program: PromptProgram,
    winner: Option[SkillDocument],
) -> EvalResult[Option[str]]:
    match winner:
        case Some(document):
            return _stage_patch(request, deps, program, document).map(Some)
        case _:
            return Ok(NOTHING)


def _receipt(
    request: OptimizerRequest,
    view: QuarantinedDatasetView,
    program: PromptProgram,
    found: _SearchResult,
    patch_rel: Option[str],
    launches_used: NonNegInt,
) -> OptimizerReceipt:
    return OptimizerReceipt(
        adapter_name=request.adapter_name,
        promotion_status="unpromoted_candidate" if patch_rel.is_some() else "no_viable_candidate",
        skill_id=view.skill_id,
        harness=request.harness,
        seed_sha256=make_candidate_sha256(program.seed.render()),
        candidate_sha256=found.winner.map(lambda doc: make_candidate_sha256(doc.render())),
        candidate_patch_rel=patch_rel,
        launches_used=launches_used,
        max_cli_launches=request.max_cli_launches,
        train_count=len(view.train),
        val_count=len(view.val),
        test_quarantined_count=view.test_quarantined_count,
        os_sandbox_active=request.os_sandbox_active,
    )


def run_gepa_search(
    request: OptimizerRequest,
    deps: AdapterRuntimeDeps,
    view: QuarantinedDatasetView,
    components: RunnerComponents,
    launches_used: Callable[[], NonNegInt],
) -> EvalResult[OptimizerReceipt]:
    """Search train/val only, stage an unapplied 0600 patch, and never auto-promote."""

    def finish(
        run_dir: Path, program: PromptProgram, found: _SearchResult
    ) -> EvalResult[OptimizerReceipt]:
        return _optional_patch(request, deps, program, found.winner).bind(
            lambda patch_rel: _emit(run_dir, program, found, patch_rel)
        )

    def _emit(
        run_dir: Path, program: PromptProgram, found: _SearchResult, patch_rel: Option[str]
    ) -> EvalResult[OptimizerReceipt]:
        receipt = _receipt(request, view, program, found, patch_rel, launches_used())
        document = receipt_json(receipt, found.snapshot)
        return write_receipt(deps.fs, run_dir, document).map(lambda _: receipt)

    return enforce_sandbox_policy(request).bind(
        lambda _: _prepare_run_dir(request, deps).bind(
            lambda run_dir: _load_seed(request, deps).bind(
                lambda program: _search(program, view, components).bind(
                    lambda found: finish(run_dir, program, found)
                )
            )
        )
    )
