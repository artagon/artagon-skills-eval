"""Analyze paired NTM lab experiments with family-level inference."""

from __future__ import annotations

from collections.abc import Mapping
from statistics import fmean
from typing import Literal

from expression import Ok

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.primitives import (
    MODEL_SENTINELS,
    NonNegInt,
    SafeId,
    SeedUint64,
    UnitFloat,
    static_redacted_literal,
)
from artagon_eval_core.domain.protocol import ArmSpec
from artagon_eval_core.domain.stats import (
    BootstrapCi,
    holm_bonferroni_adjust,
    paired_bootstrap_ci,
    paired_sign_flip_pvalue,
)
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_skills.workflows.support import guard_arms, invalid


class LabPair(FrozenModel):
    task_id: SafeId
    family: SafeId
    baseline_score: NullableOption[UnitFloat]
    candidate_score: NullableOption[UnitFloat]
    baseline_context: str
    candidate_context: str
    baseline_model: str
    candidate_model: str
    audit: Literal["clean", "violation", "unknown"] = "unknown"


class LabComparison(FrozenModel):
    comparison_id: SafeId
    pairs: tuple[LabPair, ...]


class LabExperiment(FrozenModel):
    arms: tuple[ArmSpec, ...]
    seed: SeedUint64
    comparisons: tuple[LabComparison, ...]


class LabHealth(FrozenModel):
    planned: NonNegInt
    usable: NonNegInt
    missing_score: NonNegInt
    mismatched_context: NonNegInt
    audit_clean: NonNegInt
    audit_violation: NonNegInt
    audit_unknown: NonNegInt


class _Inference(FrozenModel):
    comparison_id: SafeId
    health: LabHealth
    paired_families: NonNegInt
    lift: float | None
    confidence_interval: BootstrapCi | None
    p_value: UnitFloat


class LabSummary(FrozenModel):
    inference: _Inference
    holm_p_value: UnitFloat


class LabReport(FrozenModel):
    comparisons: tuple[LabSummary, ...]


def _matching(pair: LabPair) -> bool:
    return (
        bool(pair.baseline_context.strip())
        and pair.baseline_model.strip().casefold() not in MODEL_SENTINELS
        and pair.baseline_context == pair.candidate_context
        and pair.baseline_model == pair.candidate_model
    )


def _scored(pair: LabPair) -> bool:
    return pair.baseline_score.is_some() and pair.candidate_score.is_some()


def _means(pairs: tuple[LabPair, ...]) -> tuple[float, ...]:
    groups: dict[str, list[float]] = {}
    for pair in pairs:
        diff = pair.candidate_score.default_value(0.0) - pair.baseline_score.default_value(0.0)
        groups.setdefault(pair.family, []).append(diff)
    return tuple(fmean(groups[family]) for family in sorted(groups))


def _summary(comparison: LabComparison, seed: int) -> _Inference:
    pairs = tuple(sorted(comparison.pairs, key=lambda pair: pair.task_id))
    usable = tuple(
        pair for pair in pairs if _scored(pair) and _matching(pair) and pair.audit != "violation"
    )
    means = _means(usable)
    return _Inference(
        comparison_id=comparison.comparison_id,
        health=_health(pairs, len(usable)),
        paired_families=len(means),
        lift=fmean(means) if means else None,
        confidence_interval=paired_bootstrap_ci(means, seed=seed) if len(means) >= 2 else None,
        p_value=paired_sign_flip_pvalue(means, seed=seed) if len(means) >= 2 else 1.0,
    )


def _health(pairs: tuple[LabPair, ...], usable: int) -> LabHealth:
    return LabHealth(
        planned=len(pairs),
        usable=usable,
        missing_score=sum(not _scored(pair) for pair in pairs),
        mismatched_context=sum(not _matching(pair) for pair in pairs),
        audit_clean=sum(pair.audit == "clean" for pair in pairs),
        audit_violation=sum(pair.audit == "violation" for pair in pairs),
        audit_unknown=sum(pair.audit == "unknown" for pair in pairs),
    )


def _unique_pairs(comparison: LabComparison) -> bool:
    return len({pair.task_id for pair in comparison.pairs}) == len(comparison.pairs)


def _check_experiment(experiment: LabExperiment) -> EvalResult[None]:
    comparisons = experiment.comparisons
    if not experiment.arms or not comparisons:
        return invalid(
            "empty_lab", static_redacted_literal("NTM lab requires arms and comparisons")
        )
    if len({item.comparison_id for item in comparisons}) != len(comparisons):
        return invalid("duplicate_comparison", static_redacted_literal("Duplicate lab comparison"))
    if any(not _unique_pairs(item) for item in comparisons):
        return invalid("duplicate_lab_task", static_redacted_literal("Duplicate lab task pair"))
    return Ok(None)


def _analyze(experiment: LabExperiment) -> LabReport:
    comparisons = tuple(sorted(experiment.comparisons, key=lambda item: item.comparison_id))
    summaries = tuple(_summary(item, experiment.seed) for item in comparisons)
    adjusted = holm_bonferroni_adjust(tuple(item.p_value for item in summaries))
    return LabReport(
        comparisons=tuple(
            LabSummary(inference=item, holm_p_value=value)
            for item, value in zip(summaries, adjusted, strict=True)
        )
    )


def ntm_lab(experiment: LabExperiment, *, env: Mapping[str, str]) -> EvalResult[LabReport]:
    return (
        guard_arms(env, experiment.arms)
        .bind(lambda _: _check_experiment(experiment))
        .map(lambda _: _analyze(experiment))
    )
