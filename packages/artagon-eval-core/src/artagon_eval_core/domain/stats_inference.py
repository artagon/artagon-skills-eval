"""Pure ITT trial scoring, paired bootstrap CI, sign-flip permutation, and Holm-Bonferroni."""

from __future__ import annotations

import itertools
import math
import random
from typing import Annotated, Final, Literal, Self

from expression import NOTHING
from pydantic import Field, model_validator
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import NormativeExitCode
from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.primitives import (
    ArmId,
    BlockId,
    CampaignId,
    NonEmptyStr,
    NonNegInt,
    PositiveInt,
    TrialId,
    UnitFloat,
)
from artagon_eval_core.domain.trace_models import TraceWireStatus
from artagon_eval_core.domain.types import FrozenModel, PersistentMap

DEFAULT_MAX_CENSORED_BLOCK_FRACTION: Final[float] = 0.20
DEFAULT_BOOTSTRAP_RESAMPLES: Final[int] = 2000
MIN_BOOTSTRAP_RESAMPLES: Final[int] = 100
DEFAULT_PERMUTATION_SAMPLES: Final[int] = 10_000
MIN_PERMUTATION_SAMPLES: Final[int] = 1000
DEFAULT_ALPHA: Final[float] = 0.05
EXACT_SIGN_FLIP_MAX_N: Final[int] = 16
_SIGN_FLIP_TOLERANCE: Final[float] = 1e-12
_SIGN_FLIP_SEED_MASK: Final[int] = 0x5A5A5A5A

FiniteFloat = Annotated[float, Field(allow_inf_nan=False)]
LiftFloat = Annotated[float, Field(ge=-1.0, le=1.0, allow_inf_nan=False)]
OpenUnitFloat = Annotated[float, Field(gt=0.0, lt=1.0, allow_inf_nan=False)]
CampaignVerdictKind = Literal[
    "completed", "inconclusive_quota_censored", "cassette_miss_threshold_exceeded"
]
AnalysisExitCode = Literal[
    NormativeExitCode.OK, NormativeExitCode.VERIFIER_CASSETTE, NormativeExitCode.QUOTA_CENSORED
]


class TrialScoreSample(FrozenModel):
    """One scheduled trial slot; a slot with no trace is projected as `status="failed"`."""

    trial_id: TrialId
    block_id: BlockId
    arm_id: ArmId
    randomization_unit_id: NullableOption[NonEmptyStr] = NOTHING
    status: TraceWireStatus
    exit_code: NullableOption[int] = NOTHING
    verified_success: NullableOption[bool] = NOTHING
    judge_score: NullableOption[FiniteFloat] = NOTHING
    cassette_miss: bool = False


class BootstrapCi(FrozenModel):
    """Percentile bootstrap confidence interval; `resamples == 0` marks a degenerate interval."""

    low: FiniteFloat
    high: FiniteFloat
    confidence: OpenUnitFloat = 0.95
    resamples: NonNegInt = 0

    @model_validator(mode="after")
    def _validate_ordered(self) -> Self:
        if self.low > self.high:
            msg = "BootstrapCi.low must be <= BootstrapCi.high"
            raise ValueError(msg)
        return self


class PairedLift(FrozenModel):
    """Mean paired lift over blocks with a bootstrap CI over randomization units."""

    paired_blocks: NonNegInt
    randomization_units: NonNegInt
    mean_lift: LiftFloat
    ci: BootstrapCi


class ArmComparison(FrozenModel):
    """Treatment-vs-baseline ITT lift with its cassette-clean (no cassette miss) sensitivity."""

    baseline_arm_id: ArmId
    treatment_arm_id: ArmId
    itt: PairedLift
    sensitivity: PairedLift
    p_value_raw: UnitFloat
    p_value_holm: UnitFloat
    significant_holm: bool


class ArmSummary(FrozenModel):
    arm_id: ArmId
    valid_blocks: NonNegInt
    itt_mean_score: UnitFloat
    sensitivity_no_cassette_miss_blocks: NonNegInt
    sensitivity_no_cassette_miss_mean_score: UnitFloat


class CampaignAnalysisPolicy(FrozenModel):
    max_censored_fraction: UnitFloat = DEFAULT_MAX_CENSORED_BLOCK_FRACTION
    alpha: OpenUnitFloat = DEFAULT_ALPHA
    confidence: OpenUnitFloat = 0.95
    bootstrap_resamples: PositiveInt = DEFAULT_BOOTSTRAP_RESAMPLES
    permutation_samples: PositiveInt = DEFAULT_PERMUTATION_SAMPLES
    cassette_replay_enabled: bool = False
    cassette_miss_threshold: UnitFloat = 0.0
    confounded_billing_path: bool = False


DEFAULT_ANALYSIS_POLICY: Final[CampaignAnalysisPolicy] = CampaignAnalysisPolicy()


class CampaignAnalysis(FrozenModel):
    """Whole-block quota censoring, primary ITT paired lift, and Holm-adjusted comparisons."""

    schema_version: Literal["harness-eval-summary/v1"] = "harness-eval-summary/v1"
    campaign_id: CampaignId
    verdict: CampaignVerdictKind
    recommended_exit_code: AnalysisExitCode
    confounded_billing_path: bool
    baseline_arm_id: ArmId
    total_blocks: NonNegInt
    valid_blocks: NonNegInt
    censored_block_ids: tuple[BlockId, ...]
    censored_block_fraction: UnitFloat
    cassette_miss_rate: UnitFloat
    cassette_threshold_exceeded: bool
    policy: CampaignAnalysisPolicy
    arms: PersistentMap[ArmId, ArmSummary]
    comparisons: tuple[ArmComparison, ...]


def _require_finite(values: tuple[float, ...], label: str) -> tuple[float, ...]:
    if not all(math.isfinite(value) for value in values):
        msg = f"{label} must contain only finite floats"
        raise ValueError(msg)
    return values


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def score_trial_itt(sample: TrialScoreSample) -> float:
    """Intention-To-Treat scalar outcome in [0.0, 1.0] for one scheduled trial."""
    verified = sample.verified_success
    if sample.status != "completed" or verified.map(lambda ok: not ok).default_value(False):
        return 0.0
    clean_exit = sample.exit_code.map(lambda code: code == 0).default_value(True)
    unjudged = 1.0 if verified.default_value(False) or clean_exit else 0.0
    return sample.judge_score.map(lambda score: _clamp(score, 0.0, 1.0)).default_value(unjudged)


def paired_bootstrap_ci(
    diffs: tuple[float, ...],
    *,
    seed: int,
    resamples: int = DEFAULT_BOOTSTRAP_RESAMPLES,
    confidence: float = 0.95,
) -> BootstrapCi:
    """Seeded percentile bootstrap CI of the mean paired difference; raises on non-finite input."""
    values = _require_finite(diffs, "diffs")
    if not 0.0 < confidence < 1.0:
        msg = "confidence must lie strictly between 0 and 1"
        raise ValueError(msg)
    n = len(values)
    if n < 2:
        point = values[0] if values else 0.0
        return BootstrapCi(low=point, high=point, confidence=confidence, resamples=0)
    rng = random.Random(seed)  # noqa: S311 - deterministic resampling, not cryptography
    draws = max(MIN_BOOTSTRAP_RESAMPLES, resamples)
    means = sorted(sum(values[rng.randrange(n)] for _ in range(n)) / n for _ in range(draws))
    alpha = 1.0 - confidence
    lo_idx = int(_clamp(math.floor((alpha / 2.0) * draws), 0, draws - 1))
    hi_idx = int(_clamp(math.ceil((1.0 - alpha / 2.0) * draws) - 1, lo_idx, draws - 1))
    floor, ceiling = min(values), max(values)
    return BootstrapCi(
        low=_clamp(means[lo_idx], floor, ceiling),
        high=_clamp(means[hi_idx], floor, ceiling),
        confidence=confidence,
        resamples=draws,
    )


def _exact_sign_flip_pvalue(values: tuple[float, ...], observed: float) -> float:
    n = len(values)
    extreme = sum(
        1
        for signs in itertools.product((-1.0, 1.0), repeat=n)
        if abs(sum(s * d for s, d in zip(signs, values, strict=True)) / n) + _SIGN_FLIP_TOLERANCE
        >= observed
    )
    return min(1.0, extreme / (1 << n))


def paired_sign_flip_pvalue(
    diffs: tuple[float, ...],
    *,
    seed: int,
    permutations: int = DEFAULT_PERMUTATION_SAMPLES,
) -> float:
    """Two-sided paired sign-flip p-value: exact for n <= 16, seeded Monte Carlo above."""
    values = _require_finite(diffs, "diffs")
    n = len(values)
    observed = abs(sum(values) / n) if n else 0.0
    if observed == 0.0:
        return 1.0
    if n <= EXACT_SIGN_FLIP_MAX_N:
        return _exact_sign_flip_pvalue(values, observed)
    rng = random.Random(seed ^ _SIGN_FLIP_SEED_MASK)  # noqa: S311 - deterministic, not crypto
    draws = max(MIN_PERMUTATION_SAMPLES, permutations)
    extreme = 1 + sum(
        1
        for _ in range(draws)
        if abs(sum((d if rng.getrandbits(1) else -d) for d in values) / n) + _SIGN_FLIP_TOLERANCE
        >= observed
    )
    return min(1.0, extreme / (draws + 1))


def holm_bonferroni_adjust(raw_pvalues: tuple[float, ...]) -> tuple[float, ...]:
    """Step-down Holm-Bonferroni familywise-adjusted p-values in input order."""
    values = _require_finite(raw_pvalues, "raw_pvalues")
    m = len(values)
    order = sorted(range(m), key=lambda idx: values[idx])
    stepped = itertools.accumulate(
        (min(1.0, _clamp(values[idx], 0.0, 1.0) * (m - rank)) for rank, idx in enumerate(order)),
        lambda running, candidate: max(running, candidate),
    )
    by_index = HashTrieMap(zip(order, stepped, strict=True))
    return tuple(by_index[idx] for idx in range(m))
