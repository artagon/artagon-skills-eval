"""Pure campaign statistical analysis facade with whole-block censoring and ITT paired lift."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from expression import NOTHING, Error, Ok, Option
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult, NormativeExitCode, SchemaUsageError
from artagon_eval_core.domain.primitives import (
    ArmId,
    BlockId,
    CampaignId,
    RedactedStr,
    static_redacted_literal,
)
from artagon_eval_core.domain.stats_inference import (
    DEFAULT_ALPHA,
    DEFAULT_ANALYSIS_POLICY,
    DEFAULT_BOOTSTRAP_RESAMPLES,
    DEFAULT_MAX_CENSORED_BLOCK_FRACTION,
    DEFAULT_PERMUTATION_SAMPLES,
    EXACT_SIGN_FLIP_MAX_N,
    MIN_BOOTSTRAP_RESAMPLES,
    MIN_PERMUTATION_SAMPLES,
    AnalysisExitCode,
    ArmComparison,
    ArmSummary,
    BootstrapCi,
    CampaignAnalysis,
    CampaignAnalysisPolicy,
    CampaignVerdictKind,
    FiniteFloat,
    LiftFloat,
    OpenUnitFloat,
    PairedLift,
    TrialScoreSample,
    holm_bonferroni_adjust,
    paired_bootstrap_ci,
    paired_sign_flip_pvalue,
    score_trial_itt,
)

__all__ = [
    "DEFAULT_ALPHA",
    "DEFAULT_ANALYSIS_POLICY",
    "DEFAULT_BOOTSTRAP_RESAMPLES",
    "DEFAULT_MAX_CENSORED_BLOCK_FRACTION",
    "DEFAULT_PERMUTATION_SAMPLES",
    "EXACT_SIGN_FLIP_MAX_N",
    "MIN_BOOTSTRAP_RESAMPLES",
    "MIN_PERMUTATION_SAMPLES",
    "AnalysisExitCode",
    "ArmComparison",
    "ArmSummary",
    "BootstrapCi",
    "CampaignAnalysis",
    "CampaignAnalysisPolicy",
    "CampaignVerdictKind",
    "FiniteFloat",
    "LiftFloat",
    "OpenUnitFloat",
    "PairedLift",
    "TrialScoreSample",
    "analyze_campaign",
    "holm_bonferroni_adjust",
    "paired_bootstrap_ci",
    "paired_sign_flip_pvalue",
    "score_trial_itt",
]


@dataclass(frozen=True, slots=True)
class _Block:
    block_id: BlockId
    unit_id: str
    censored: bool
    miss_trials: int
    trials: int
    scores: HashTrieMap[ArmId, float]


@dataclass(frozen=True, slots=True)
class _Comparer:
    base: ArmId
    seed: int
    valid: tuple[_Block, ...]
    clean: tuple[_Block, ...]
    inconclusive: bool
    policy: CampaignAnalysisPolicy


def _mean(values: tuple[float, ...]) -> float:
    return sum(values) / len(values) if values else 0.0


def _first_seen[T](items: tuple[T, ...]) -> tuple[T, ...]:
    first = HashTrieMap((item, idx) for idx, item in reversed(tuple(enumerate(items))))
    return tuple(item for idx, item in enumerate(items) if first[item] == idx)


def _group_by[K, V](pairs: Iterable[tuple[K, V]]) -> HashTrieMap[K, tuple[V, ...]]:
    grouped: HashTrieMap[K, tuple[V, ...]] = HashTrieMap()
    for key, value in pairs:
        grouped = grouped.insert(key, (*grouped.get(key, ()), value))
    return grouped


def _score_block(block_id: BlockId, slots: tuple[TrialScoreSample, ...]) -> _Block:
    misses = sum(1 for s in slots if s.cassette_miss or s.status == "cassette_miss_failed")
    return _Block(
        block_id=block_id,
        unit_id=slots[0].randomization_unit_id.default_value(str(block_id)),
        censored=any(s.status == "quota_censored" for s in slots),
        miss_trials=misses,
        trials=len(slots),
        scores=HashTrieMap((s.arm_id, score_trial_itt(s)) for s in slots),
    )


def _score_blocks(samples: tuple[TrialScoreSample, ...]) -> tuple[_Block, ...]:
    grouped = _group_by((sample.block_id, sample) for sample in samples)
    block_ids = _first_seen(tuple(sample.block_id for sample in samples))
    return tuple(_score_block(block_id, grouped[block_id]) for block_id in block_ids)


def _cassette_clean(blocks: tuple[_Block, ...]) -> tuple[_Block, ...]:
    return tuple(block for block in blocks if block.miss_trials == 0)


def _ratio(numerator: int, denominator: int) -> float:
    return numerator / denominator if denominator else 0.0


def _lifts(blocks: tuple[_Block, ...], base: ArmId, treat: ArmId) -> tuple[float, ...]:
    return tuple(b.scores.get(treat, 0.0) - b.scores.get(base, 0.0) for b in blocks)


def _unit_mean_diffs(blocks: tuple[_Block, ...], base: ArmId, treat: ArmId) -> tuple[float, ...]:
    unit_ids = tuple(b.unit_id for b in blocks)
    grouped = _group_by(zip(unit_ids, _lifts(blocks, base, treat), strict=True))
    return tuple(_mean(grouped[unit_id]) for unit_id in _first_seen(unit_ids))


def _paired_lift(cmp: _Comparer, blocks: tuple[_Block, ...], treat: ArmId, seed: int) -> PairedLift:
    lifts = _lifts(blocks, cmp.base, treat)
    units = _unit_mean_diffs(blocks, cmp.base, treat)
    resamples, confidence = cmp.policy.bootstrap_resamples, cmp.policy.confidence
    return PairedLift(
        paired_blocks=len(lifts),
        randomization_units=len(units),
        mean_lift=_mean(lifts),
        ci=paired_bootstrap_ci(units, seed=seed, resamples=resamples, confidence=confidence),
    )


def _build_comparisons(cmp: _Comparer, arm_ids: tuple[ArmId, ...]) -> tuple[ArmComparison, ...]:
    treatments = tuple(arm for arm in arm_ids if arm != cmp.base)
    raw = tuple(
        paired_sign_flip_pvalue(
            _unit_mean_diffs(cmp.valid, cmp.base, treat),
            seed=cmp.seed + 2000 + idx + 1,
            permutations=cmp.policy.permutation_samples,
        )
        for idx, treat in enumerate(treatments)
    )
    holm = holm_bonferroni_adjust(raw)
    return tuple(
        ArmComparison(
            baseline_arm_id=cmp.base,
            treatment_arm_id=treat,
            itt=_paired_lift(cmp, cmp.valid, treat, cmp.seed + idx + 1),
            sensitivity=_paired_lift(cmp, cmp.clean, treat, cmp.seed + 1000 + idx + 1),
            p_value_raw=raw[idx],
            p_value_holm=holm[idx],
            significant_holm=(not cmp.inconclusive) and holm[idx] <= cmp.policy.alpha,
        )
        for idx, treat in enumerate(treatments)
    )


def _arm_summary(arm: ArmId, cmp: _Comparer) -> ArmSummary:
    itt = tuple(b.scores.get(arm, 0.0) for b in cmp.valid)
    sens = tuple(b.scores.get(arm, 0.0) for b in cmp.clean)
    return ArmSummary(
        arm_id=arm,
        valid_blocks=len(itt),
        itt_mean_score=_mean(itt),
        sensitivity_no_cassette_miss_blocks=len(sens),
        sensitivity_no_cassette_miss_mean_score=_mean(sens),
    )


def _schema_error(reason_code: str, message: RedactedStr) -> SchemaUsageError:
    return SchemaUsageError(reason_code=reason_code, message=message)


def _has_duplicate_samples(samples: tuple[TrialScoreSample, ...]) -> bool:
    slots = frozenset((sample.block_id, sample.arm_id) for sample in samples)
    trial_ids = frozenset(sample.trial_id for sample in samples)
    return len(slots) != len(samples) or len(trial_ids) != len(samples)


def _resolve_baseline(
    arm_ids: tuple[ArmId, ...],
    baseline: Option[ArmId],
    samples: tuple[TrialScoreSample, ...],
) -> EvalResult[ArmId]:
    if not arm_ids or len(frozenset(arm_ids)) != len(arm_ids):
        message = static_redacted_literal("arm_ids must be a non-empty tuple of unique arm ids")
        return Error(_schema_error("analysis_invalid_arm_ids", message))
    base = baseline.default_value(arm_ids[0])
    if base not in arm_ids or any(sample.arm_id not in arm_ids for sample in samples):
        message = static_redacted_literal("baseline and sample arm ids must all be in arm_ids")
        return Error(_schema_error("analysis_unknown_arm_id", message))
    if _has_duplicate_samples(samples):
        message = static_redacted_literal("samples must be unique per trial and per block arm")
        return Error(_schema_error("analysis_duplicate_sample", message))
    return Ok(base)


def _verdict(inconclusive: bool, exceeded: bool) -> tuple[CampaignVerdictKind, AnalysisExitCode]:
    if inconclusive:
        return "inconclusive_quota_censored", NormativeExitCode.QUOTA_CENSORED
    if exceeded:
        return "cassette_miss_threshold_exceeded", NormativeExitCode.VERIFIER_CASSETTE
    return "completed", NormativeExitCode.OK


def _analyze(
    campaign_id: CampaignId,
    arm_ids: tuple[ArmId, ...],
    base: ArmId,
    samples: tuple[TrialScoreSample, ...],
    seed: int,
    policy: CampaignAnalysisPolicy,
) -> CampaignAnalysis:
    blocks = _score_blocks(samples)
    valid = tuple(b for b in blocks if not b.censored)
    censored = tuple(b.block_id for b in blocks if b.censored)
    fraction = _ratio(len(censored), len(blocks))
    inconclusive = fraction > policy.max_censored_fraction
    miss_rate = _ratio(sum(b.miss_trials for b in valid), sum(b.trials for b in valid))
    exceeded = policy.cassette_replay_enabled and miss_rate > policy.cassette_miss_threshold
    verdict, exit_code = _verdict(inconclusive, exceeded)
    cmp = _Comparer(base, seed, valid, _cassette_clean(valid), inconclusive, policy)
    return CampaignAnalysis(
        campaign_id=campaign_id,
        verdict=verdict,
        recommended_exit_code=exit_code,
        confounded_billing_path=policy.confounded_billing_path,
        baseline_arm_id=base,
        total_blocks=len(blocks),
        valid_blocks=len(valid),
        censored_block_ids=censored,
        censored_block_fraction=fraction,
        cassette_miss_rate=miss_rate,
        cassette_threshold_exceeded=exceeded,
        policy=policy,
        arms=HashTrieMap((arm, _arm_summary(arm, cmp)) for arm in arm_ids),
        comparisons=_build_comparisons(cmp, arm_ids),
    )


def analyze_campaign(
    *,
    campaign_id: CampaignId,
    arm_ids: tuple[ArmId, ...],
    samples: tuple[TrialScoreSample, ...],
    seed: int,
    baseline_arm_id: Option[ArmId] = NOTHING,
    policy: CampaignAnalysisPolicy = DEFAULT_ANALYSIS_POLICY,
) -> EvalResult[CampaignAnalysis]:
    """Whole-block quota censoring, ITT paired lift, cassette sensitivity, and Holm-Bonferroni."""
    return _resolve_baseline(arm_ids, baseline_arm_id, samples).map(
        lambda base: _analyze(campaign_id, arm_ids, base, samples, seed, policy)
    )
