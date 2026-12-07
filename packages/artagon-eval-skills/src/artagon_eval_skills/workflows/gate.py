"""Evaluate paired holdout cases with durable custody admission."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from statistics import fmean
from typing import Protocol

from expression import Error, Ok

from artagon_eval_core.domain.errors import BillingGuardError, EvalResult
from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.outcome import (
    GateVerdict,
    PromotionEvidence,
    evaluate_promotion_gate,
)
from artagon_eval_core.domain.primitives import (
    ConfinedScratchPath,
    EffortLevel,
    HarnessName,
    ModelId,
    RelativeRepoPath,
    SafeId,
    SeedUint64,
    SkillId,
    UnitFloat,
    static_redacted_literal,
)
from artagon_eval_core.domain.protocol import ArmSpec, DraftProtocol
from artagon_eval_core.domain.splits import TestEvalCase, holdout_split_digest
from artagon_eval_core.domain.stats import paired_sign_flip_pvalue
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_core.ports.effects import FilesystemPort, HmacCustodyPort
from artagon_eval_core.shell.custody_fs import tamper
from artagon_eval_skills.contracts._invariants import normalize_prompt_text
from artagon_eval_skills.workflows.gate_receipt import GateRecord, record_gate
from artagon_eval_skills.workflows.lanes_build import LanePlan
from artagon_eval_skills.workflows.support import (
    confine_run,
    content_digest,
    guard_protocol,
    invalid,
    read_model,
)


class GateTarget(FrozenModel):
    skill_id: SkillId
    skill_path: RelativeRepoPath
    candidate_path: RelativeRepoPath = "candidate.SKILL.md"


class PairedScores(FrozenModel):
    baseline: UnitFloat
    candidate: UnitFloat


class HoldoutArm(FrozenModel):
    arm_id: SafeId
    harness: HarnessName
    model: NullableOption[ModelId]
    effort: NullableOption[EffortLevel]


class HoldoutTrial(FrozenModel):
    case: TestEvalCase
    baseline: str
    candidate: str
    baseline_arm: HoldoutArm
    candidate_arm: HoldoutArm
    candidate_first: bool


class HoldoutEvaluator(Protocol):
    def __call__(self, trial: HoldoutTrial, /) -> EvalResult[PairedScores]: ...


class _Comparison(FrozenModel):
    target: GateTarget
    before: str
    after: str
    cases: tuple[TestEvalCase, ...]
    seed: SeedUint64
    baseline_arm: HoldoutArm
    candidate_arm: HoldoutArm


def check_skill_target(target: GateTarget) -> EvalResult[None]:
    parts = Path(target.skill_path).parts
    skill = ("skills", target.skill_id, "SKILL.md")
    if parts == skill or (len(parts) == 5 and parts[0] == "plugins" and parts[2:] == skill):
        return Ok(None)
    return Error(tamper("invalid_gate_skill_target"))


def _holdout(draft: DraftProtocol) -> EvalResult[tuple[TestEvalCase, ...]]:
    if any(task.split.is_none() for task in draft.tasks):
        return invalid("missing_task_split", static_redacted_literal("Every task needs a split"))
    cases = tuple(
        TestEvalCase(
            task_id=task.task_id,
            prompt=task.prompt,
            content_sha256=content_digest(normalize_prompt_text(task.prompt)),
        )
        for task in draft.tasks
        if task.split.default_value(None) == "test"
    )
    if not cases or len(draft.arms) != 2:
        return invalid(
            "unpaired_holdout",
            static_redacted_literal("Gate requires two arms and an explicit holdout split"),
        )
    if len(cases) > draft.budget.max_calls.default_value(len(cases)):
        return Error(
            BillingGuardError(
                reason_code="holdout_launch_budget_exhausted",
                message=static_redacted_literal("Holdout launch budget is smaller than the split"),
            )
        )
    return Ok(tuple(sorted(cases, key=lambda case: case.task_id)))


def _differences(
    comparison: _Comparison, evaluate: HoldoutEvaluator
) -> EvalResult[tuple[float, ...]]:
    scores: list[float] = []
    for index, case in enumerate(comparison.cases):
        observed = evaluate(
            HoldoutTrial(
                case=case,
                baseline=comparison.before,
                candidate=comparison.after,
                baseline_arm=comparison.baseline_arm,
                candidate_arm=comparison.candidate_arm,
                candidate_first=bool((index + comparison.seed) % 2),
            )
        )
        if isinstance(observed, Error):
            return Error(observed.error)
        scores.append(observed.ok.candidate - observed.ok.baseline)
    return Ok(tuple(scores))


def _verdict(comparison: _Comparison, deltas: tuple[float, ...]) -> GateVerdict:
    return evaluate_promotion_gate(
        PromotionEvidence(
            skill_id=comparison.target.skill_id,
            baseline_sha256=content_digest(comparison.before),
            candidate_sha256=content_digest(comparison.after),
            lift=fmean(deltas),
            p_value=paired_sign_flip_pvalue(deltas, seed=comparison.seed),
            paired_units=len(deltas),
        )
    )


def _evaluate_and_record(
    fs: FilesystemPort,
    custody: HmacCustodyPort,
    run: ConfinedScratchPath,
    comparison: _Comparison,
    evaluate: HoldoutEvaluator,
) -> EvalResult[GateRecord]:
    test_digest = holdout_split_digest(comparison.cases)
    with fs.exclusive_lock(run.path / ".holdout.lock") as locked:
        return (
            locked.bind(lambda _: _check_plan(fs, run.path, test_digest))
            .bind(
                lambda _: custody.increment_holdout_ledger(
                    skill_id=comparison.target.skill_id,
                    test_digest=test_digest,
                    allow_holdout_reuse=False,
                    max_calls_before_reuse=3,
                )
            )
            .bind(
                lambda entry: fs.atomic_write_0600(run.path / "gate.json", b"").bind(
                    lambda _: _differences(comparison, evaluate).bind(
                        lambda deltas: record_gate(
                            fs,
                            custody,
                            run,
                            GateRecord(
                                run_id=run.run_id,
                                skill_path=comparison.target.skill_path,
                                candidate_path=comparison.target.candidate_path,
                                test_digest=test_digest,
                                holdout_count=entry.new_eval_count,
                                verdict=_verdict(comparison, deltas),
                            ),
                        )
                    )
                )
            )
        )


def _check_plan(fs: FilesystemPort, run: Path, digest: str) -> EvalResult[None]:
    path = run / "lane-plan.json"
    try:
        _ = path.lstat()
    except FileNotFoundError:
        return Ok(None)
    except OSError:
        return Error(tamper("lane_plan_stat_failed"))
    parsed = read_model(fs, path, LanePlan)
    if isinstance(parsed, Error):
        return Error(parsed.error)
    if digest != parsed.ok.suite.test_digest_sha256:
        return Error(tamper("holdout_split_digest_mismatch"))
    return Ok(None)


def _read_comparison(
    fs: FilesystemPort,
    repo_root: Path,
    run: ConfinedScratchPath,
    target: GateTarget,
    draft: DraftProtocol,
    cases: tuple[TestEvalCase, ...],
) -> EvalResult[_Comparison]:
    return (
        fs.resolve_contained(repo_root, target.skill_path)
        .bind(fs.read_regular_utf8)
        .bind(
            lambda baseline: (
                fs.resolve_contained(run.path, target.candidate_path)
                .bind(fs.read_regular_utf8)
                .map(
                    lambda candidate: _Comparison(
                        target=target,
                        before=baseline,
                        after=candidate,
                        cases=cases,
                        seed=draft.seed,
                        baseline_arm=_runner_arm(draft.arms[0]),
                        candidate_arm=_runner_arm(draft.arms[1]),
                    )
                )
            )
        )
    )


def _runner_arm(arm: ArmSpec) -> HoldoutArm:
    return HoldoutArm(arm_id=arm.arm_id, harness=arm.harness, model=arm.model, effort=arm.effort)


def gate(
    fs: FilesystemPort,
    custody: HmacCustodyPort,
    repo_root: Path,
    run_dir: Path,
    target: GateTarget,
    draft: DraftProtocol,
    *,
    env: Mapping[str, str],
    evaluate: HoldoutEvaluator,
) -> EvalResult[GateRecord]:
    return (
        guard_protocol(env, draft)
        .bind(lambda _: check_skill_target(target))
        .bind(lambda _: _holdout(draft))
        .bind(
            lambda cases: confine_run(fs, repo_root, run_dir).bind(
                lambda run: _read_comparison(fs, repo_root, run, target, draft, cases).bind(
                    lambda comparison: fs.create_private_dir_0700(run.path).bind(
                        lambda _: _evaluate_and_record(fs, custody, run, comparison, evaluate)
                    )
                )
            )
        )
    )
