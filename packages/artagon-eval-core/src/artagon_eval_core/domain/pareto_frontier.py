"""Pure Pareto dominance, Tier-0 feasible frontier construction, and policy-driven selection."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol, assert_never

from expression import NOTHING, Error, Ok, Option, Some
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult, SchemaUsageError
from artagon_eval_core.domain.pareto_policies import (
    DominanceRelation,
    DominanceVerdict,
    EpsilonConstraintPolicy,
    FrontierType,
    HypervolumePolicy,
    KneePolicy,
    LexicographicPolicy,
    ParetoCandidate,
    ParetoFrontierSnapshot,
    SelectionPolicy,
    policy_objectives,
)
from artagon_eval_core.domain.primitives import static_redacted_literal

type _RankKey = tuple[float, float, int, str]


@dataclass(frozen=True, slots=True)
class _Point:
    """One candidate projected onto an ordered objective vector (all objectives maximized)."""

    candidate: ParetoCandidate
    vector: tuple[float, ...]

    @property
    def key(self) -> tuple[int, str]:
        return (self.candidate.candidate_index, self.candidate.candidate_sha256)


def _points(
    candidates: tuple[ParetoCandidate, ...], objectives: tuple[str, ...]
) -> EvalResult[tuple[_Point, ...]]:
    if any(name not in cand.scores for cand in candidates for name in objectives):
        message = static_redacted_literal("Every candidate must score every compared objective")
        return Error(SchemaUsageError(reason_code="pareto_missing_objective", message=message))
    return Ok(tuple(_Point(c, tuple(c.scores[name] for name in objectives)) for c in candidates))


def _canonical_points(
    candidates: tuple[ParetoCandidate, ...], objectives: tuple[str, ...]
) -> EvalResult[tuple[_Point, ...]]:
    if len(frozenset(cand.candidate_index for cand in candidates)) != len(candidates):
        message = static_redacted_literal("Candidates must have unique candidate_index values")
        return Error(SchemaUsageError(reason_code="pareto_duplicate_candidate", message=message))
    return _points(candidates, objectives).map(_canonical_order)


def _point_key(point: _Point) -> tuple[int, str]:
    return point.key


def _canonical_order(points: tuple[_Point, ...]) -> tuple[_Point, ...]:
    return tuple(sorted(points, key=_point_key))


def _score_dominates(a: tuple[float, ...], b: tuple[float, ...], epsilon: float = 0.0) -> bool:
    pairs = tuple(zip(a, b, strict=True))
    return all(vb - va <= epsilon for va, vb in pairs) and any(va > vb for va, vb in pairs)


def _dominates(a: _Point, b: _Point, epsilon: float) -> bool:
    if a.candidate.tier0_passed != b.candidate.tier0_passed:
        return a.candidate.tier0_passed
    return _score_dominates(a.vector, b.vector, epsilon)


def _verdict(a: _Point, b: _Point, epsilon: float) -> DominanceVerdict:
    a_wins, b_wins = _dominates(a, b, epsilon), _dominates(b, a, epsilon)
    if a_wins == b_wins:
        tie: DominanceRelation = "equal" if a.vector == b.vector else "incomparable"
        return DominanceVerdict(relation=tie, epsilon=epsilon)
    winner, loser = (a, b) if a_wins else (b, a)
    strict: DominanceRelation = "dominates" if a_wins else "dominated_by"
    return DominanceVerdict(
        relation=strict,
        winner_index=Some(winner.candidate.candidate_index),
        loser_index=Some(loser.candidate.candidate_index),
        epsilon=epsilon,
        tier0_decided=a.candidate.tier0_passed != b.candidate.tier0_passed,
    )


def compute_dominance(
    a: ParetoCandidate,
    b: ParetoCandidate,
    *,
    objectives: tuple[str, ...] = (),
    epsilon: float = 0.0,
) -> EvalResult[DominanceVerdict]:
    """Compare `a` against `b`: Tier-0 pass beats Tier-0 fail, then (epsilon-)Pareto dominance.

    With no explicit `objectives` both candidates must score the same objective set. The strict
    relation is irreflexive and transitive for `epsilon == 0.0`.
    """
    if not (math.isfinite(epsilon) and epsilon >= 0.0):
        message = static_redacted_literal("Dominance epsilon must be a finite non-negative float")
        return Error(SchemaUsageError(reason_code="pareto_invalid_epsilon", message=message))
    names = objectives or tuple(sorted(frozenset(a.scores.keys()) | frozenset(b.scores.keys())))
    return _points((a, b), names).map(lambda pts: _verdict(pts[0], pts[1], epsilon))


def _front(points: tuple[_Point, ...]) -> tuple[_Point, ...]:
    feasible = tuple(p for p in points if p.candidate.tier0_passed)
    return tuple(
        p for p in feasible if not any(_score_dominates(q.vector, p.vector) for q in feasible)
    )


def _best(pool: tuple[_Point, ...], rank: Callable[[_Point], _RankKey]) -> Option[_Point]:
    return Some(min(pool, key=rank)) if pool else NOTHING


def _select_lexicographic(front: tuple[_Point, ...], policy: LexicographicPolicy) -> Option[_Point]:
    pool: tuple[_Point, ...] = front
    for position in range(len(policy.objective_order)):
        if len(pool) <= 1:
            break
        best = max(p.vector[position] for p in pool)
        pool = tuple(p for p in pool if best - p.vector[position] <= policy.tie_tolerance)
    return _best(pool, lambda p: (0.0, 0.0, *p.key))


def _normalize(
    vector: tuple[float, ...], lows: tuple[float, ...], highs: tuple[float, ...]
) -> tuple[float, ...]:
    """Min-max normalize onto [0, 1]; a degenerate axis counts as fully achieved (1.0)."""
    return tuple(
        1.0 if hi == lo else (value - lo) / (hi - lo)
        for value, lo, hi in zip(vector, lows, highs, strict=True)
    )


def _select_knee(front: tuple[_Point, ...], policy: KneePolicy) -> Option[_Point]:
    if not front:
        return NOTHING
    names = policy.objectives
    raw = tuple(policy.weights.get(name, 0.0) if policy.weights else 1.0 for name in names)
    weights = tuple(weight / sum(raw) for weight in raw)
    lows = tuple(min(p.vector[axis] for p in front) for axis in range(len(names)))
    highs = tuple(max(p.vector[axis] for p in front) for axis in range(len(names)))

    def rank(point: _Point) -> _RankKey:
        norms = _normalize(point.vector, lows, highs)
        gap = sum(w * (1.0 - norm) ** 2 for w, norm in zip(weights, norms, strict=True))
        utility = sum(w * value for w, value in zip(weights, point.vector, strict=True))
        return (math.sqrt(gap), -utility, *point.key)

    return _best(front, rank)


def _select_hypervolume(front: tuple[_Point, ...], policy: HypervolumePolicy) -> Option[_Point]:
    refs = tuple(policy.reference_point.get(name, 0.0) for name in policy.objectives)

    def rank(point: _Point) -> _RankKey:
        volume = math.prod(max(0.0, v - ref) for v, ref in zip(point.vector, refs, strict=True))
        return (-volume, -sum(point.vector), *point.key)

    return _best(front, rank)


def _select_epsilon(front: tuple[_Point, ...], policy: EpsilonConstraintPolicy) -> Option[_Point]:
    floors = tuple(policy.floors[name] for name in sorted(policy.floors.keys()))
    eligible = tuple(
        p
        for p in front
        if all(floor - v <= policy.epsilon for floor, v in zip(floors, p.vector[1:], strict=True))
    )

    def rank(point: _Point) -> _RankKey:
        scores = tuple(point.candidate.scores.values())
        return (-point.vector[0], -sum(scores) / len(scores), *point.key)

    return _best(eligible, rank)


def _select(front: tuple[_Point, ...], policy: SelectionPolicy) -> Option[_Point]:
    match policy:
        case LexicographicPolicy():
            return _select_lexicographic(front, policy)
        case KneePolicy():
            return _select_knee(front, policy)
        case HypervolumePolicy():
            return _select_hypervolume(front, policy)
        case EpsilonConstraintPolicy():
            return _select_epsilon(front, policy)
    assert_never(policy)


def _no_scores() -> HashTrieMap[str, float]:
    return HashTrieMap()


def _snapshot(
    points: tuple[_Point, ...], policy: SelectionPolicy, frontier_type: FrontierType
) -> ParetoFrontierSnapshot:
    front = _front(points)
    front_indices = frozenset(p.candidate.candidate_index for p in front)
    selected = _select(front, policy).map(lambda p: p.candidate)
    feasible = sum(1 for p in points if p.candidate.tier0_passed)
    return ParetoFrontierSnapshot(
        frontier_type=frontier_type,
        policy_kind=policy.kind,
        objectives=policy_objectives(policy),
        total_candidates=len(points),
        feasible_count=feasible,
        non_dominated_indices=tuple(p.candidate.candidate_index for p in front),
        dominated_indices=tuple(
            p.candidate.candidate_index
            for p in points
            if p.candidate.candidate_index not in front_indices
        ),
        selected_index=selected.map(lambda cand: cand.candidate_index),
        selected_scores=selected.map(lambda cand: cand.scores).default_with(_no_scores),
        tier0_filtered=feasible < len(points),
    )


def pareto_front(
    candidates: tuple[ParetoCandidate, ...], objectives: tuple[str, ...]
) -> EvalResult[tuple[ParetoCandidate, ...]]:
    """Tier-0 feasible non-dominated candidates in canonical `(index, sha256)` order."""
    return _canonical_points(candidates, objectives).map(
        lambda pts: tuple(p.candidate for p in _front(pts))
    )


def select_candidate(
    candidates: tuple[ParetoCandidate, ...], policy: SelectionPolicy
) -> EvalResult[Option[ParetoCandidate]]:
    """Deterministically pick one frontier candidate; `Nothing` when no candidate is eligible."""
    return _canonical_points(candidates, policy_objectives(policy)).map(
        lambda pts: _select(_front(pts), policy).map(lambda p: p.candidate)
    )


def build_pareto_frontier(
    candidates: tuple[ParetoCandidate, ...],
    policy: SelectionPolicy,
    *,
    frontier_type: FrontierType = FrontierType.INSTANCE,
) -> EvalResult[ParetoFrontierSnapshot]:
    """Build the frontier snapshot (front, dominated set, selected point) for one policy."""
    return _canonical_points(candidates, policy_objectives(policy)).map(
        lambda pts: _snapshot(pts, policy, frontier_type)
    )


class CandidateSelector[PolicyT](Protocol):
    """Strategy port: choose at most one candidate under a policy."""

    def select(
        self, candidates: tuple[ParetoCandidate, ...], policy: PolicyT
    ) -> EvalResult[Option[ParetoCandidate]]: ...


@dataclass(frozen=True, slots=True)
class FrontierSelector:
    """Default `CandidateSelector` over the Tier-0 feasible non-dominated front."""

    def select(
        self, candidates: tuple[ParetoCandidate, ...], policy: SelectionPolicy
    ) -> EvalResult[Option[ParetoCandidate]]:
        return select_candidate(candidates, policy)


def select_with_policy[PolicyT](
    selector: CandidateSelector[PolicyT],
    candidates: tuple[ParetoCandidate, ...],
    policy: PolicyT,
) -> EvalResult[Option[ParetoCandidate]]:
    """Delegate selection to a type-matched `CandidateSelector` strategy."""
    return selector.select(candidates, policy)
