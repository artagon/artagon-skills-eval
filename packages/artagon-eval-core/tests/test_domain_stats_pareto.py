"""Property and example tests for the pure stats and Pareto domain modules."""

from __future__ import annotations

import math
import re

import pytest
from expression import NOTHING, Error, Ok, Option, Result, Some
from hypothesis import given, strategies as st
from pydantic import TypeAdapter, ValidationError
from rpds import HashTrieMap

from artagon_eval_core.domain import pareto
from artagon_eval_core.domain.errors import EvalError, NormativeExitCode, SchemaUsageError
from artagon_eval_core.domain.pareto import (
    DominanceVerdict,
    EpsilonConstraintPolicy,
    FrontierSelector,
    FrontierType,
    HypervolumePolicy,
    KneePolicy,
    LexicographicPolicy,
    ParetoCandidate,
    ParetoFrontierSnapshot,
    SelectionPolicy,
    TargetScope,
    build_pareto_frontier,
    compute_dominance,
    make_candidate_sha256,
    pareto_front,
    select_candidate,
    select_with_policy,
)
from artagon_eval_core.domain.primitives import ArmId, BlockId, CampaignId, TrialId
from artagon_eval_core.domain.stats import (
    EXACT_SIGN_FLIP_MAX_N,
    MIN_BOOTSTRAP_RESAMPLES,
    BootstrapCi,
    CampaignAnalysis,
    CampaignAnalysisPolicy,
    TrialScoreSample,
    analyze_campaign,
    holm_bonferroni_adjust,
    paired_bootstrap_ci,
    paired_sign_flip_pvalue,
    score_trial_itt,
)
from artagon_eval_core.domain.trace_models import TraceWireStatus

_OBJECTIVES = ("quality", "economy")
_GRID = (0.0, 0.25, 0.5, 0.75, 1.0)
_STATUSES: tuple[TraceWireStatus, ...] = (
    "completed",
    "failed",
    "timeout",
    "quota_censored",
    "billing_violation",
    "isolation_failed",
    "multiplexer_failed",
    "cassette_miss_failed",
)
_CAMPAIGN = CampaignId("campaign-1")
_BASE, _TREAT, _OTHER = ArmId("baseline"), ArmId("treatment"), ArmId("other")

_diffs = st.lists(
    st.floats(min_value=-1.0, max_value=1.0, allow_nan=False), min_size=0, max_size=12
).map(tuple)
_pvalues = st.lists(
    st.floats(min_value=0.0, max_value=1.0, allow_nan=False), min_size=0, max_size=8
).map(tuple)
_seeds = st.integers(min_value=0, max_value=2**32 - 1)


def _ok[T](res: Result[T, EvalError]) -> T:
    match res:
        case Ok(value):
            return value
        case _:
            pytest.fail(f"expected Ok result, got {res!r}")


def _err(res: Result[object, EvalError]) -> EvalError:
    match res:
        case Error(err):
            return err
        case _:
            pytest.fail("expected Error result")


def _sample(
    block: int,
    arm: ArmId,
    status: TraceWireStatus = "completed",
    *,
    cassette_miss: bool = False,
) -> TrialScoreSample:
    return TrialScoreSample(
        trial_id=TrialId(f"t-{block}-{arm}"),
        block_id=BlockId(f"block-{block}"),
        arm_id=arm,
        status=status,
        exit_code=Some(0) if status == "completed" else Some(1),
        cassette_miss=cassette_miss,
    )


def _candidate(index: int, scores: tuple[float, ...], *, tier0: bool = True) -> ParetoCandidate:
    return ParetoCandidate(
        candidate_index=index,
        candidate_sha256=make_candidate_sha256(f"candidate-{index}"),
        scores=HashTrieMap(zip(_OBJECTIVES, scores, strict=True)),
        tier0_passed=tier0,
    )


_score_vectors = st.tuples(st.sampled_from(_GRID), st.sampled_from(_GRID))
_points = st.tuples(_score_vectors, st.booleans())
_candidate_sets = st.lists(_points, min_size=0, max_size=7).map(
    lambda points: tuple(
        _candidate(index, scores, tier0=tier0) for index, (scores, tier0) in enumerate(points)
    )
)
_policies: st.SearchStrategy[SelectionPolicy] = st.sampled_from(
    (
        LexicographicPolicy(objective_order=_OBJECTIVES),
        LexicographicPolicy(objective_order=("economy", "quality"), tie_tolerance=0.25),
        KneePolicy(objectives=_OBJECTIVES),
        KneePolicy(objectives=_OBJECTIVES, weights=HashTrieMap({"quality": 0.75, "economy": 0.25})),
        HypervolumePolicy(objectives=_OBJECTIVES),
        HypervolumePolicy(objectives=_OBJECTIVES, reference_point=HashTrieMap({"quality": 0.25})),
        EpsilonConstraintPolicy(primary_objective="quality"),
        EpsilonConstraintPolicy(
            primary_objective="quality", floors=HashTrieMap({"economy": 0.5}), epsilon=0.0
        ),
    )
)


def _dominates(a: ParetoCandidate, b: ParetoCandidate) -> bool:
    return _ok(compute_dominance(a, b)).relation == "dominates"


# ------------------------------------------------------------------ stats: bootstrap CI


@pytest.mark.property
@given(diffs=_diffs, seed=_seeds)
def test_bootstrap_ci_is_ordered_bounded_and_deterministic(
    diffs: tuple[float, ...], seed: int
) -> None:
    ci = paired_bootstrap_ci(diffs, seed=seed, resamples=MIN_BOOTSTRAP_RESAMPLES)
    assert ci == paired_bootstrap_ci(diffs, seed=seed, resamples=MIN_BOOTSTRAP_RESAMPLES)
    assert math.isfinite(ci.low)
    assert math.isfinite(ci.high)
    assert ci.low <= ci.high
    floor, ceiling = (min(diffs), max(diffs)) if diffs else (0.0, 0.0)
    assert floor <= ci.low
    assert ci.high <= ceiling


@pytest.mark.property
@given(
    diffs=_diffs,
    seed=_seeds,
    levels=st.tuples(
        st.floats(min_value=0.5, max_value=0.99), st.floats(min_value=0.5, max_value=0.99)
    ),
)
def test_bootstrap_ci_is_monotone_in_confidence(
    diffs: tuple[float, ...], seed: int, levels: tuple[float, float]
) -> None:
    narrow_level, wide_level = min(levels), max(levels)
    narrow = paired_bootstrap_ci(diffs, seed=seed, resamples=200, confidence=narrow_level)
    wide = paired_bootstrap_ci(diffs, seed=seed, resamples=200, confidence=wide_level)
    assert wide.low <= narrow.low
    assert narrow.high <= wide.high


@pytest.mark.property
@given(value=st.floats(min_value=-1.0, max_value=1.0, allow_nan=False), seed=_seeds)
def test_bootstrap_ci_of_constant_differences_is_a_point(value: float, seed: int) -> None:
    ci = paired_bootstrap_ci((value,) * 5, seed=seed, resamples=MIN_BOOTSTRAP_RESAMPLES)
    assert ci.low == pytest.approx(value)
    assert ci.high == pytest.approx(value)


def test_bootstrap_ci_degenerate_and_invalid_inputs() -> None:
    assert paired_bootstrap_ci((), seed=1) == BootstrapCi(low=0.0, high=0.0, resamples=0)
    assert paired_bootstrap_ci((0.25,), seed=1) == BootstrapCi(low=0.25, high=0.25, resamples=0)
    assert paired_bootstrap_ci((0.1, 0.2), seed=1, resamples=1).resamples == MIN_BOOTSTRAP_RESAMPLES
    with pytest.raises(ValueError, match="finite"):
        _ = paired_bootstrap_ci((0.1, math.nan), seed=1)
    with pytest.raises(ValueError, match="finite"):
        _ = paired_bootstrap_ci((0.1, math.inf), seed=1)
    with pytest.raises(ValueError, match="confidence"):
        _ = paired_bootstrap_ci((0.1, 0.2), seed=1, confidence=1.0)
    with pytest.raises(ValidationError):
        _ = BootstrapCi(low=0.5, high=0.25)


# ------------------------------------------------------------------ stats: sign flip


@pytest.mark.property
@given(diffs=_diffs, seed=_seeds)
def test_sign_flip_pvalue_is_a_probability_and_sign_symmetric(
    diffs: tuple[float, ...], seed: int
) -> None:
    p_value = paired_sign_flip_pvalue(diffs, seed=seed)
    assert 0.0 < p_value <= 1.0
    assert p_value == paired_sign_flip_pvalue(tuple(-d for d in diffs), seed=seed)
    assert p_value == paired_sign_flip_pvalue(diffs, seed=seed + 1)  # exact branch ignores seed


def test_sign_flip_pvalue_known_values() -> None:
    assert paired_sign_flip_pvalue((), seed=1) == 1.0
    assert paired_sign_flip_pvalue((0.0, 0.0, 0.0), seed=1) == 1.0
    assert paired_sign_flip_pvalue((0.1, 0.4, -0.2, 0.3), seed=3) == pytest.approx(0.375)
    # 5 same-sign differences: only the all-plus and all-minus assignments are as extreme.
    assert paired_sign_flip_pvalue((0.5,) * 5, seed=3) == pytest.approx(2 / 32)
    with pytest.raises(ValueError, match="finite"):
        _ = paired_sign_flip_pvalue((math.nan,), seed=1)


def test_sign_flip_monte_carlo_branch_is_seeded_and_bounded() -> None:
    diffs = tuple(0.05 * ((idx % 5) - 1) for idx in range(EXACT_SIGN_FLIP_MAX_N + 4))
    first = paired_sign_flip_pvalue(diffs, seed=7, permutations=1000)
    assert first == paired_sign_flip_pvalue(diffs, seed=7, permutations=1000)
    assert 0.0 < first <= 1.0
    strong = paired_sign_flip_pvalue((0.9,) * (EXACT_SIGN_FLIP_MAX_N + 4), seed=7)
    assert strong < 0.01


# ------------------------------------------------------------------ stats: Holm-Bonferroni


@pytest.mark.property
@given(raw=_pvalues)
def test_holm_adjustment_is_monotone_bounded_and_never_below_raw(raw: tuple[float, ...]) -> None:
    adjusted = holm_bonferroni_adjust(raw)
    assert len(adjusted) == len(raw)
    for p_raw, p_adj in zip(raw, adjusted, strict=True):
        assert 0.0 <= p_adj <= 1.0
        assert p_adj >= p_raw
    for i, p_i in enumerate(raw):
        for j, p_j in enumerate(raw):
            if p_i <= p_j:
                assert adjusted[i] <= adjusted[j]


@pytest.mark.property
@given(data=st.data(), raw=_pvalues)
def test_holm_adjustment_is_permutation_equivariant(
    data: st.DataObject, raw: tuple[float, ...]
) -> None:
    order = data.draw(st.permutations(range(len(raw))))
    adjusted = holm_bonferroni_adjust(raw)
    shuffled = holm_bonferroni_adjust(tuple(raw[idx] for idx in order))
    assert shuffled == pytest.approx(tuple(adjusted[idx] for idx in order))


def test_holm_adjustment_known_values() -> None:
    assert holm_bonferroni_adjust(()) == ()
    assert holm_bonferroni_adjust((0.03,)) == pytest.approx((0.03,))
    assert holm_bonferroni_adjust((0.01, 0.04, 0.03, 0.5)) == pytest.approx((0.04, 0.09, 0.09, 0.5))
    with pytest.raises(ValueError, match="finite"):
        _ = holm_bonferroni_adjust((0.1, math.nan))


# ------------------------------------------------------------------ stats: ITT and analysis


@pytest.mark.property
@given(
    status=st.sampled_from(_STATUSES),
    exit_code=st.one_of(st.none(), st.integers(min_value=0, max_value=255)),
    verified=st.one_of(st.none(), st.booleans()),
    judge=st.one_of(st.none(), st.floats(min_value=-5.0, max_value=5.0, allow_nan=False)),
)
def test_itt_score_is_a_unit_float_and_zero_unless_completed(
    status: TraceWireStatus, exit_code: int | None, verified: bool | None, judge: float | None
) -> None:
    sample = TrialScoreSample(
        trial_id=TrialId("t-1"),
        block_id=BlockId("block-1"),
        arm_id=_BASE,
        status=status,
        exit_code=NOTHING if exit_code is None else Some(exit_code),
        verified_success=NOTHING if verified is None else Some(verified),
        judge_score=NOTHING if judge is None else Some(judge),
    )
    score = score_trial_itt(sample)
    assert 0.0 <= score <= 1.0
    if status != "completed" or verified is False:
        assert score == 0.0


def test_analyze_campaign_reports_full_lift_and_round_trips() -> None:
    samples = tuple(
        sample
        for block in range(6)
        for sample in (_sample(block, _BASE, "failed"), _sample(block, _TREAT))
    )
    analysis = _ok(
        analyze_campaign(campaign_id=_CAMPAIGN, arm_ids=(_BASE, _TREAT), samples=samples, seed=11)
    )
    assert analysis.verdict == "completed"
    assert analysis.recommended_exit_code == NormativeExitCode.OK
    assert analysis.baseline_arm_id == _BASE
    assert (analysis.total_blocks, analysis.valid_blocks) == (6, 6)
    (comparison,) = analysis.comparisons
    assert comparison.itt.mean_lift == pytest.approx(1.0)
    assert comparison.itt.paired_blocks == 6
    assert comparison.p_value_raw == pytest.approx(2 / 64)
    assert comparison.significant_holm
    assert analysis.arms[_TREAT].itt_mean_score == pytest.approx(1.0)
    assert CampaignAnalysis.model_validate_json(analysis.model_dump_json()) == analysis
    again = analyze_campaign(
        campaign_id=_CAMPAIGN, arm_ids=(_BASE, _TREAT), samples=samples, seed=11
    )
    assert _ok(again) == analysis


def test_analyze_campaign_censors_whole_blocks_and_blocks_significance() -> None:
    samples = (
        *(_sample(block, arm) for block in range(2) for arm in (_BASE, _TREAT)),
        _sample(2, _BASE, "quota_censored"),
        _sample(2, _TREAT),
    )
    analysis = _ok(
        analyze_campaign(campaign_id=_CAMPAIGN, arm_ids=(_BASE, _TREAT), samples=samples, seed=5)
    )
    assert analysis.verdict == "inconclusive_quota_censored"
    assert analysis.recommended_exit_code == NormativeExitCode.QUOTA_CENSORED
    assert analysis.censored_block_ids == (BlockId("block-2"),)
    assert analysis.valid_blocks == 2
    assert not any(comparison.significant_holm for comparison in analysis.comparisons)


def test_analyze_campaign_flags_cassette_miss_threshold() -> None:
    samples = (
        _sample(0, _BASE),
        _sample(0, _TREAT, cassette_miss=True),
        _sample(1, _BASE),
        _sample(1, _TREAT),
    )
    policy = CampaignAnalysisPolicy(cassette_replay_enabled=True, cassette_miss_threshold=0.1)
    analysis = _ok(
        analyze_campaign(
            campaign_id=_CAMPAIGN, arm_ids=(_BASE, _TREAT), samples=samples, seed=5, policy=policy
        )
    )
    assert analysis.verdict == "cassette_miss_threshold_exceeded"
    assert analysis.recommended_exit_code == NormativeExitCode.VERIFIER_CASSETTE
    assert analysis.cassette_miss_rate == pytest.approx(0.25)
    assert analysis.comparisons[0].sensitivity.paired_blocks == 1


@pytest.mark.parametrize(
    ("arm_ids", "samples", "baseline", "reason"),
    [
        ((), (), NOTHING, "analysis_invalid_arm_ids"),
        ((_BASE, _BASE), (), NOTHING, "analysis_invalid_arm_ids"),
        ((_BASE, _TREAT), (), Some(_OTHER), "analysis_unknown_arm_id"),
        ((_BASE, _TREAT), (_sample(0, _OTHER),), NOTHING, "analysis_unknown_arm_id"),
        (
            (_BASE, _TREAT),
            (_sample(0, _BASE), _sample(0, _BASE)),
            NOTHING,
            "analysis_duplicate_sample",
        ),
    ],
)
def test_analyze_campaign_rejects_malformed_input(
    arm_ids: tuple[ArmId, ...],
    samples: tuple[TrialScoreSample, ...],
    baseline: Option[ArmId],
    reason: str,
) -> None:
    result = analyze_campaign(
        campaign_id=_CAMPAIGN, arm_ids=arm_ids, samples=samples, seed=1, baseline_arm_id=baseline
    )
    err = _err(result)
    assert isinstance(err, SchemaUsageError)
    assert err.reason_code == reason
    assert err.exit_code == NormativeExitCode.SCHEMA_USAGE


# ------------------------------------------------------------------ pareto: dominance


@pytest.mark.property
@given(point=_points)
def test_dominance_is_irreflexive(point: tuple[tuple[float, float], bool]) -> None:
    candidate = _candidate(0, point[0], tier0=point[1])
    verdict = _ok(compute_dominance(candidate, candidate))
    assert verdict.relation == "equal"
    assert verdict.winner_index == NOTHING
    assert verdict.loser_index == NOTHING


@pytest.mark.property
@given(points=st.tuples(_points, _points, _points))
def test_dominance_is_transitive_and_antisymmetric(
    points: tuple[
        tuple[tuple[float, float], bool],
        tuple[tuple[float, float], bool],
        tuple[tuple[float, float], bool],
    ],
) -> None:
    a, b, c = (
        _candidate(index, scores, tier0=tier0) for index, (scores, tier0) in enumerate(points)
    )
    if _dominates(a, b):
        assert not _dominates(b, a)
        assert _ok(compute_dominance(b, a)).relation == "dominated_by"
    if _dominates(a, b) and _dominates(b, c):
        assert _dominates(a, c)


def test_dominance_chain_and_tier0_precedence() -> None:
    low, mid, high = (
        _candidate(0, (0.25, 0.25)),
        _candidate(1, (0.5, 0.25)),
        _candidate(2, (0.5, 0.75)),
    )
    assert _dominates(mid, low)
    assert _dominates(high, mid)
    assert _dominates(high, low)
    assert _ok(
        compute_dominance(_candidate(3, (1.0, 0.0)), _candidate(4, (0.0, 1.0)))
    ).relation == ("incomparable")
    unsafe_best = _candidate(5, (1.0, 1.0), tier0=False)
    verdict = _ok(compute_dominance(low, unsafe_best))
    assert verdict == DominanceVerdict(
        relation="dominates", winner_index=Some(0), loser_index=Some(5), tier0_decided=True
    )


def test_dominance_epsilon_and_error_paths() -> None:
    a, b = _candidate(0, (1.0, 0.5)), _candidate(1, (0.0, 0.6))
    assert _ok(compute_dominance(a, b)).relation == "incomparable"
    assert _ok(compute_dominance(a, b, epsilon=0.2)).relation == "dominates"
    for bad_epsilon in (-0.1, math.inf, math.nan):
        assert _err(compute_dominance(a, b, epsilon=bad_epsilon)).reason_code == (
            "pareto_invalid_epsilon"
        )
    missing = compute_dominance(a, b, objectives=("quality", "latency"))
    assert _err(missing).reason_code == "pareto_missing_objective"
    with pytest.raises(ValidationError):
        _ = DominanceVerdict(relation="dominates")
    with pytest.raises(ValidationError):
        _ = DominanceVerdict(relation="equal", winner_index=Some(1), loser_index=Some(2))


# ------------------------------------------------------------------ pareto: frontier and selection


@pytest.mark.property
@given(candidates=_candidate_sets, policy=_policies)
def test_frontier_snapshot_partitions_and_selects_a_non_dominated_point(
    candidates: tuple[ParetoCandidate, ...], policy: SelectionPolicy
) -> None:
    snapshot = _ok(build_pareto_frontier(candidates, policy))
    by_index = {candidate.candidate_index: candidate for candidate in candidates}
    front = frozenset(snapshot.non_dominated_indices)
    assert front | frozenset(snapshot.dominated_indices) == frozenset(by_index)
    assert front.isdisjoint(snapshot.dominated_indices)
    assert snapshot.total_candidates == len(candidates)
    assert snapshot.feasible_count == sum(1 for candidate in candidates if candidate.tier0_passed)
    assert snapshot.tier0_filtered == (snapshot.feasible_count < len(candidates))
    feasible = tuple(candidate for candidate in candidates if candidate.tier0_passed)
    names = snapshot.objectives  # the frontier compares only the objectives the policy names

    def beats(a: ParetoCandidate, b: ParetoCandidate) -> bool:
        return _ok(compute_dominance(a, b, objectives=names)).relation == "dominates"

    for index in front:
        assert by_index[index].tier0_passed
        assert not any(beats(other, by_index[index]) for other in feasible)
    for candidate in feasible:
        if candidate.candidate_index not in front:
            assert any(beats(by_index[index], candidate) for index in front)
    selected = _ok(select_candidate(candidates, policy))
    assert snapshot.selected_index == selected.map(lambda cand: cand.candidate_index)
    for chosen in selected.to_seq():
        assert chosen.candidate_index in front
        assert snapshot.selected_scores == chosen.scores
    assert _ok(select_with_policy(FrontierSelector(), candidates, policy)) == selected


@pytest.mark.property
@given(data=st.data(), candidates=_candidate_sets, policy=_policies)
def test_frontier_is_independent_of_candidate_order(
    data: st.DataObject, candidates: tuple[ParetoCandidate, ...], policy: SelectionPolicy
) -> None:
    shuffled = tuple(data.draw(st.permutations(candidates)))
    assert _ok(build_pareto_frontier(shuffled, policy)) == _ok(
        build_pareto_frontier(candidates, policy)
    )
    assert _ok(pareto_front(shuffled, _OBJECTIVES)) == _ok(pareto_front(candidates, _OBJECTIVES))


def test_frontier_examples_per_policy() -> None:
    candidates = (
        _candidate(0, (1.0, 0.0)),
        _candidate(1, (0.75, 0.75)),
        _candidate(2, (0.0, 1.0)),
        _candidate(3, (0.5, 0.5)),
        _candidate(4, (1.0, 1.0), tier0=False),
    )
    front = _ok(pareto_front(candidates, _OBJECTIVES))
    assert tuple(candidate.candidate_index for candidate in front) == (0, 1, 2)

    def pick(policy: SelectionPolicy) -> int:
        chosen = _ok(select_candidate(candidates, policy))
        return chosen.map(lambda cand: cand.candidate_index).default_value(-1)

    assert pick(LexicographicPolicy(objective_order=_OBJECTIVES)) == 0
    assert pick(LexicographicPolicy(objective_order=("economy", "quality"))) == 2
    assert pick(KneePolicy(objectives=_OBJECTIVES)) == 1
    assert pick(HypervolumePolicy(objectives=_OBJECTIVES)) == 1
    assert pick(EpsilonConstraintPolicy(primary_objective="quality")) == 0
    floors = HashTrieMap({"economy": 0.5})
    assert pick(EpsilonConstraintPolicy(primary_objective="quality", floors=floors)) == 1
    strict_floor = HashTrieMap({"economy": 1.0})
    assert pick(EpsilonConstraintPolicy(primary_objective="quality", floors=strict_floor)) == 2
    blocked = EpsilonConstraintPolicy(primary_objective="quality", floors=strict_floor)
    no_economy = candidates[:2]  # no feasible candidate reaches the economy floor
    assert _ok(select_candidate(no_economy, blocked)) == NOTHING
    snapshot = _ok(build_pareto_frontier(no_economy, blocked, frontier_type=FrontierType.HYBRID))
    assert snapshot.selected_index == NOTHING
    assert snapshot.selected_scores == HashTrieMap()
    assert snapshot.frontier_type is FrontierType.HYBRID
    assert snapshot.non_dominated_indices == (0, 1)
    full = _ok(build_pareto_frontier(candidates, LexicographicPolicy(objective_order=_OBJECTIVES)))
    assert full.dominated_indices == (3, 4)
    assert full.tier0_filtered
    assert ParetoFrontierSnapshot.model_validate_json(snapshot.model_dump_json()) == snapshot


def test_frontier_error_paths_and_model_guards() -> None:
    policy = LexicographicPolicy(objective_order=_OBJECTIVES)
    duplicate = (_candidate(0, (0.5, 0.5)), _candidate(0, (0.25, 0.25)))
    assert (
        _err(build_pareto_frontier(duplicate, policy)).reason_code == "pareto_duplicate_candidate"
    )
    other = LexicographicPolicy(objective_order=("latency",))
    assert _err(select_candidate((_candidate(0, (0.5, 0.5)),), other)).reason_code == (
        "pareto_missing_objective"
    )
    assert _ok(build_pareto_frontier((), policy)).selected_index == NOTHING
    with pytest.raises(ValidationError):
        _ = LexicographicPolicy(objective_order=("quality", "quality"))
    with pytest.raises(ValidationError):
        _ = LexicographicPolicy(objective_order=())
    with pytest.raises(ValidationError):
        _ = KneePolicy(objectives=_OBJECTIVES, weights=HashTrieMap({"latency": 1.0}))
    with pytest.raises(ValidationError):
        _ = HypervolumePolicy(objectives=_OBJECTIVES, reference_point=HashTrieMap({"quality": 1.0}))
    with pytest.raises(ValidationError):
        _ = EpsilonConstraintPolicy(
            primary_objective="quality", floors=HashTrieMap({"quality": 0.5})
        )
    with pytest.raises(ValidationError):
        _ = ParetoCandidate(candidate_index=0, candidate_sha256="a" * 64, scores=HashTrieMap())
    # A HashTrieMap instance skips PersistentMap item validation; the models re-check it.
    for bad_scores in ({"quality": 1.5}, {"quality": math.nan}, {"Quality!": 0.5}):
        with pytest.raises(ValidationError):
            _ = ParetoCandidate(
                candidate_index=0, candidate_sha256="a" * 64, scores=HashTrieMap(bad_scores)
            )
    with pytest.raises(ValidationError):
        _ = KneePolicy(objectives=_OBJECTIVES, weights=HashTrieMap({"quality": -1.0}))


def test_selection_policy_union_round_trips_by_kind() -> None:
    adapter: TypeAdapter[SelectionPolicy] = TypeAdapter(SelectionPolicy)
    policies: tuple[SelectionPolicy, ...] = (
        LexicographicPolicy(objective_order=_OBJECTIVES),
        KneePolicy(objectives=_OBJECTIVES, weights=HashTrieMap({"quality": 1.0})),
        HypervolumePolicy(objectives=_OBJECTIVES),
        EpsilonConstraintPolicy(primary_objective="quality", floors=HashTrieMap({"economy": 0.5})),
    )
    for policy in policies:
        assert adapter.validate_json(adapter.dump_json(policy)) == policy
    with pytest.raises(ValidationError):
        _ = adapter.validate_json('{"kind": "random", "objectives": ["quality"]}')
    assert TargetScope("skill_all") is TargetScope.SKILL_ALL
    assert {member.value for member in FrontierType} == {
        "instance",
        "objective",
        "hybrid",
        "cartesian",
    }


@pytest.mark.property
@given(
    files=st.dictionaries(st.text(min_size=1, max_size=12), st.text(max_size=24), max_size=5),
    text=st.text(max_size=40),
)
def test_candidate_sha256_is_deterministic_and_order_insensitive(
    files: dict[str, str], text: str
) -> None:
    digest = make_candidate_sha256(HashTrieMap(files))
    assert re.fullmatch(r"[0-9a-f]{64}", digest) is not None
    assert digest == make_candidate_sha256(HashTrieMap(reversed(tuple(files.items()))))
    assert make_candidate_sha256(text) == make_candidate_sha256(text)
    assert re.fullmatch(r"[0-9a-f]{64}", make_candidate_sha256(text)) is not None


def test_pareto_facade_exports_resolve() -> None:
    assert all(hasattr(pareto, name) for name in pareto.__all__)
    for name in ("FrontierType", "TargetScope", "CandidateSelector", "compute_dominance"):
        assert name in pareto.__all__
