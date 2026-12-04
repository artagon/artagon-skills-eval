"""SkillSpec Phase-1 search over four operators on train and val tasks only (never test)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from expression import NOTHING, Error, Ok, Option, Some

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import ModelId, RelativeRepoPath
from artagon_eval_core.plugins.contracts import (
    AdapterRuntimeDeps,
    OptimizerReceipt,
    OptimizerRequest,
)
from artagon_eval_core.runtime.latch import CampaignAbortLatch, LaunchBudget
from artagon_eval_skillspec._common import (
    EnvProvider,
    host_environment,
    repo_root_of,
    sha256_text,
    trip_if_fatal,
)
from artagon_eval_skillspec.phase1_models import (
    PHASE1_INTENTS,
    IntentMutatorPort,
    IntentScore,
    MutationRequest,
    Phase1Intent,
    Phase1SearchConfig,
    Phase1SearchOutcome,
    RepeatScoreRequest,
    RepeatScorerPort,
)
from artagon_eval_skillspec.phase1_operators import (
    DeterministicIntentMutator,
    normalize_model,
    validate_candidate,
)
from artagon_eval_skillspec.phase1_policy import (
    bounded_gain,
    load_seed,
    preflight,
    select_winner,
)
from artagon_eval_skillspec.phase1_staging import (
    build_search_report,
    stage_candidate_patch,
    write_search_report,
)


@dataclass(frozen=True, slots=True)
class Phase1Runtime:
    """Injectable evaluator, mutator, knobs, host env probe, and per-run abort latch."""

    scorer: RepeatScorerPort
    mutator: IntentMutatorPort = field(default_factory=DeterministicIntentMutator)
    config: Phase1SearchConfig = field(default_factory=Phase1SearchConfig)
    ambient_env: EnvProvider = host_environment
    latch: CampaignAbortLatch = field(default_factory=CampaignAbortLatch)


@dataclass(frozen=True, slots=True)
class _Search:
    request: OptimizerRequest
    deps: AdapterRuntimeDeps
    runtime: Phase1Runtime
    budget: LaunchBudget
    repo_root: Path
    seed_skill_md: str
    model: Option[ModelId]


@dataclass(frozen=True, slots=True)
class _Evaluated:
    score: IntentScore
    candidate_skill_md: str


def _intent_of(score: IntentScore) -> Phase1Intent:
    return score.intent


def _score_once(
    search: _Search, intent: Phase1Intent, candidate: str, index: int
) -> EvalResult[int]:
    request, corpus = search.request, search.request.corpus
    payload = RepeatScoreRequest(
        intent=intent,
        repeat_index=index,
        seed_skill_md=search.seed_skill_md,
        candidate_skill_md=candidate,
        skill_id=corpus.skill_id,
        harness=request.harness,
        model=search.model,
        effort=request.effort,
        seed=request.seed,
        train_tasks=corpus.train_tasks,
        val_tasks=corpus.val_tasks,
    )
    return (
        search.runtime.latch.check()
        .bind(lambda _: search.budget.consume())
        .bind(lambda _: search.runtime.scorer.score_repeat(payload, search.deps))
        .bind(lambda score: bounded_gain(corpus, score))
    )


def _score_repeats(
    search: _Search, intent: Phase1Intent, candidate: str
) -> EvalResult[IntentScore]:
    gains: list[int] = []
    for index in range(search.runtime.config.repeats):
        result = _score_once(search, intent, candidate, index)
        if isinstance(result, Error):
            return Error(result.error)
        gains.append(result.ok)
        if result.ok < 0:  # One negative repeat disqualifies the operator. Save the launches.
            break
    return Ok(
        IntentScore(
            intent=intent,
            status="scored",
            repeat_gains=tuple(gains),
            candidate_sha256=Some(sha256_text(candidate)),
        )
    )


def _mutate(search: _Search, intent: Phase1Intent) -> EvalResult[str]:
    cost = search.runtime.mutator.launch_cost
    payload = MutationRequest(
        intent=intent,
        seed_skill_md=search.seed_skill_md,
        skill_id=search.request.corpus.skill_id,
        seed=search.request.seed,
    )
    return (
        search.runtime.latch.check()
        .bind(lambda _: search.budget.consume(cost) if cost else Ok(search.budget.remaining))
        .bind(lambda _: search.runtime.mutator.mutate(payload))
    )


def _evaluate_intent(search: _Search, intent: Phase1Intent) -> EvalResult[_Evaluated]:
    def classify(candidate: str) -> EvalResult[_Evaluated]:
        limit = search.runtime.config.max_skill_bytes
        verdict = validate_candidate(search.seed_skill_md, candidate, limit)
        if verdict != "scored":
            return Ok(_Evaluated(IntentScore(intent=intent, status=verdict), ""))
        return _score_repeats(search, intent, candidate).map(
            lambda score: _Evaluated(score, candidate)
        )

    return _mutate(search, intent).bind(classify)


def _evaluate_all(search: _Search) -> EvalResult[tuple[_Evaluated, ...]]:
    evaluated: list[_Evaluated] = []
    for intent in PHASE1_INTENTS:
        result = _evaluate_intent(search, intent)
        if isinstance(result, Error):
            return Error(result.error)
        evaluated.append(result.ok)
    return Ok(tuple(evaluated))


def _receipt(
    search: _Search, winner: Option[IntentScore], patch_rel: Option[RelativeRepoPath]
) -> OptimizerReceipt:
    request, corpus = search.request, search.request.corpus
    return OptimizerReceipt(
        adapter_name="skillspec",
        promotion_status="unpromoted_candidate" if patch_rel.is_some() else "no_viable_candidate",
        skill_id=corpus.skill_id,
        harness=request.harness,
        seed_sha256=sha256_text(search.seed_skill_md),
        candidate_sha256=winner.bind(lambda score: score.candidate_sha256),
        candidate_patch_rel=patch_rel,
        launches_used=request.max_cli_launches - search.budget.remaining,
        max_cli_launches=request.max_cli_launches,
        train_count=len(corpus.train_tasks),
        val_count=len(corpus.val_tasks),
        test_quarantined_count=corpus.test_quarantined_count,
        os_sandbox_active=request.os_sandbox_active,
    )


def _publish(
    search: _Search,
    scores: tuple[IntentScore, ...],
    winner: Option[IntentScore],
    patch_rel: Option[RelativeRepoPath],
) -> EvalResult[Phase1SearchOutcome]:
    receipt = _receipt(search, winner, patch_rel)
    intent = winner.map(_intent_of)
    pooled = winner.map(lambda score: sum(score.repeat_gains)).default_value(0)
    outcome = Phase1SearchOutcome(
        receipt=receipt, winning_intent=intent, pooled_net_gain=pooled, scores=scores
    )
    return write_search_report(
        search.deps.fs,
        search.repo_root,
        search.request.run_dir,
        build_search_report(receipt, intent, pooled, scores),
        search.runtime.config.report_filename,
    ).map(lambda _: outcome)


def _finish(search: _Search, evaluated: tuple[_Evaluated, ...]) -> EvalResult[Phase1SearchOutcome]:
    config = search.runtime.config
    scores = tuple(item.score for item in evaluated)
    winner = select_winner(scores, repeats=config.repeats, min_pooled_gain=config.min_pooled_gain)
    match winner:
        case Some(score):
            body = next(e.candidate_skill_md for e in evaluated if e.score.intent == score.intent)
            return stage_candidate_patch(
                search.deps.fs,
                search.repo_root,
                search.request,
                search.seed_skill_md,
                body,
                config.patch_filename,
            ).bind(lambda rel: _publish(search, scores, winner, Some(rel)))
        case _:
            return _publish(search, scores, NOTHING, NOTHING)


def _search(
    request: OptimizerRequest, deps: AdapterRuntimeDeps, runtime: Phase1Runtime
) -> EvalResult[Phase1SearchOutcome]:
    repo_root = repo_root_of(request.run_dir)

    def run(seed_skill_md: str) -> EvalResult[Phase1SearchOutcome]:
        search = _Search(
            request=request,
            deps=deps,
            runtime=runtime,
            budget=LaunchBudget(request.max_cli_launches),
            repo_root=repo_root,
            seed_skill_md=seed_skill_md,
            model=normalize_model(request.model),
        )
        return _evaluate_all(search).bind(lambda evaluated: _finish(search, evaluated))

    return (
        preflight(request, runtime.latch, runtime.ambient_env)
        .bind(lambda _: load_seed(request, deps, repo_root, runtime.config.max_skill_bytes))
        .bind(run)
    )


def run_phase1_search(
    request: OptimizerRequest, deps: AdapterRuntimeDeps, runtime: Phase1Runtime
) -> EvalResult[Phase1SearchOutcome]:
    """Run the four-operator search and stage the winner as an unapplied, unpromoted patch."""
    # A trip from any thread that shares this latch kills the active child process groups.
    runtime.latch.register_termination_hook(deps.subprocess.terminate_active_groups)
    result = _search(request, deps, runtime)
    if isinstance(result, Error):
        trip_if_fatal(runtime.latch, result.error)
    return result
