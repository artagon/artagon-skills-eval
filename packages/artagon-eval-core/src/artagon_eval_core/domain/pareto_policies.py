"""Frozen Pareto selection policies, candidates, dominance verdicts, and frontier snapshots."""

from __future__ import annotations

import hashlib
import json
import re
from enum import StrEnum
from typing import Annotated, Final, Literal, Self, assert_never

from expression import NOTHING
from pydantic import Field, StringConstraints, model_validator
from rpds import HashTrieMap

from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.primitives import NonNegFloat, NonNegInt, Sha256Hex, UnitFloat
from artagon_eval_core.domain.types import FrozenModel, PersistentMap

OBJECTIVE_NAME_PATTERN: Final[str] = r"^[a-z][a-z0-9_.-]{0,63}$"
_OBJECTIVE_NAME_RE: Final[re.Pattern[str]] = re.compile(OBJECTIVE_NAME_PATTERN)
ObjectiveName = Annotated[str, StringConstraints(pattern=OBJECTIVE_NAME_PATTERN)]
DominanceRelation = Literal["dominates", "dominated_by", "incomparable", "equal"]
ParetoPolicyKind = Literal["lexicographic", "knee", "hypervolume", "epsilon_constraint"]
ObjectiveTuple = Annotated[tuple[ObjectiveName, ...], Field(min_length=1)]


class FrontierType(StrEnum):
    """GEPA frontier granularity."""

    INSTANCE = "instance"
    OBJECTIVE = "objective"
    HYBRID = "hybrid"
    CARTESIAN = "cartesian"


class TargetScope(StrEnum):
    """Skill mutation scope a candidate is allowed to change."""

    DESCRIPTION = "description"
    BODY = "body"
    REFERENCES = "references"
    SKILL_ALL = "skill_all"


def _empty_scores() -> HashTrieMap[str, float]:
    return HashTrieMap()


def _empty_metadata() -> HashTrieMap[str, str]:
    return HashTrieMap()


def _require_unique(objectives: tuple[str, ...], field_name: str) -> None:
    if len(frozenset(objectives)) != len(objectives):
        msg = f"{field_name} must not contain duplicate objective names"
        raise ValueError(msg)


def _require_unit_map(values: HashTrieMap[str, float], field_name: str) -> None:
    """Re-check items here: a `HashTrieMap` instance skips `PersistentMap` item validation."""
    names_ok = all(_OBJECTIVE_NAME_RE.fullmatch(name) is not None for name in values)
    if not names_ok or not all(0.0 <= value <= 1.0 for value in values.values()):
        msg = f"{field_name} must map valid objective names to unit floats in [0.0, 1.0]"
        raise ValueError(msg)


def _require_subset(keys: HashTrieMap[str, float], objectives: tuple[str, ...], name: str) -> None:
    _require_unit_map(keys, name)
    if not frozenset(keys.keys()) <= frozenset(objectives):
        msg = f"{name} must only name objectives declared by the policy"
        raise ValueError(msg)


class LexicographicPolicy(FrozenModel):
    """Strict priority-order selection with a per-objective tie tolerance."""

    kind: Literal["lexicographic"] = "lexicographic"
    objective_order: ObjectiveTuple
    tie_tolerance: UnitFloat = 1e-9

    @model_validator(mode="after")
    def _validate_order(self) -> Self:
        _require_unique(self.objective_order, "objective_order")
        return self


class KneePolicy(FrozenModel):
    """Closest-to-utopia selection over min-max normalized objectives."""

    kind: Literal["knee"] = "knee"
    objectives: ObjectiveTuple
    weights: PersistentMap[ObjectiveName, UnitFloat] = Field(default_factory=_empty_scores)

    @model_validator(mode="after")
    def _validate_weights(self) -> Self:
        _require_unique(self.objectives, "objectives")
        _require_subset(self.weights, self.objectives, "weights")
        if self.weights and sum(self.weights.values()) <= 0.0:
            msg = "weights must sum to a positive value"
            raise ValueError(msg)
        return self


class HypervolumePolicy(FrozenModel):
    """Largest box volume above a reference point."""

    kind: Literal["hypervolume"] = "hypervolume"
    objectives: ObjectiveTuple
    reference_point: PersistentMap[ObjectiveName, UnitFloat] = Field(default_factory=_empty_scores)

    @model_validator(mode="after")
    def _validate_reference_point(self) -> Self:
        _require_unique(self.objectives, "objectives")
        _require_subset(self.reference_point, self.objectives, "reference_point")
        if any(value >= 1.0 for value in self.reference_point.values()):
            msg = "reference_point must be strictly below 1.0 on every objective"
            raise ValueError(msg)
        return self


class EpsilonConstraintPolicy(FrozenModel):
    """Maximize the primary objective subject to per-objective floors."""

    kind: Literal["epsilon_constraint"] = "epsilon_constraint"
    primary_objective: ObjectiveName
    floors: PersistentMap[ObjectiveName, UnitFloat] = Field(default_factory=_empty_scores)
    epsilon: UnitFloat = 0.0

    @model_validator(mode="after")
    def _validate_primary_not_in_floors(self) -> Self:
        _require_unit_map(self.floors, "floors")
        if self.primary_objective in self.floors:
            msg = "primary_objective must not also appear in floors"
            raise ValueError(msg)
        return self


SelectionPolicy = Annotated[
    LexicographicPolicy | KneePolicy | HypervolumePolicy | EpsilonConstraintPolicy,
    Field(discriminator="kind"),
]


class ParetoCandidate(FrozenModel):
    """One candidate point: maximize-oriented unit scores plus the Tier-0 safety flag."""

    candidate_index: NonNegInt
    candidate_sha256: Sha256Hex
    scores: PersistentMap[ObjectiveName, UnitFloat]
    tier0_passed: bool = True
    scalar_score: NullableOption[UnitFloat] = NOTHING
    metadata: PersistentMap[str, str] = Field(default_factory=_empty_metadata)

    @model_validator(mode="after")
    def _validate_non_empty_scores(self) -> Self:
        _require_unit_map(self.scores, "scores")
        if not self.scores:
            msg = "ParetoCandidate requires at least one objective score"
            raise ValueError(msg)
        return self


class DominanceVerdict(FrozenModel):
    """Pairwise comparison result; winner and loser are present only for a strict relation."""

    relation: DominanceRelation
    winner_index: NullableOption[NonNegInt] = NOTHING
    loser_index: NullableOption[NonNegInt] = NOTHING
    epsilon: NonNegFloat = 0.0
    tier0_decided: bool = False

    @model_validator(mode="after")
    def _validate_strict_relation_has_indices(self) -> Self:
        strict = self.relation in ("dominates", "dominated_by")
        if self.winner_index.is_some() != strict or self.loser_index.is_some() != strict:
            msg = "winner_index and loser_index are required exactly for strict relations"
            raise ValueError(msg)
        if self.tier0_decided and not strict:
            msg = "tier0_decided requires a strict dominance relation"
            raise ValueError(msg)
        return self


class ParetoFrontierSnapshot(FrozenModel):
    """Frontier telemetry for candidate receipts: indices, feasibility, and the selected point."""

    frontier_type: FrontierType
    policy_kind: ParetoPolicyKind
    objectives: ObjectiveTuple
    total_candidates: NonNegInt
    feasible_count: NonNegInt
    non_dominated_indices: tuple[NonNegInt, ...]
    dominated_indices: tuple[NonNegInt, ...]
    selected_index: NullableOption[NonNegInt] = NOTHING
    selected_scores: PersistentMap[ObjectiveName, UnitFloat] = Field(default_factory=_empty_scores)
    tier0_filtered: bool

    @model_validator(mode="after")
    def _validate_partition(self) -> Self:
        front, dominated = frozenset(self.non_dominated_indices), frozenset(self.dominated_indices)
        if front & dominated or len(front) + len(dominated) != self.total_candidates:
            msg = "frontier indices must partition the candidate set"
            raise ValueError(msg)
        if not self.selected_index.map(lambda index: index in front).default_value(True):
            msg = "selected_index must be a non-dominated candidate"
            raise ValueError(msg)
        return self


def policy_objectives(policy: SelectionPolicy) -> tuple[str, ...]:
    """Objectives a policy compares, in its canonical order."""
    match policy:
        case LexicographicPolicy():
            return policy.objective_order
        case KneePolicy() | HypervolumePolicy():
            return policy.objectives
        case EpsilonConstraintPolicy():
            return (policy.primary_objective, *sorted(policy.floors.keys()))
    assert_never(policy)


def make_candidate_sha256(payload: str | HashTrieMap[str, str]) -> Sha256Hex:
    """Deterministic 64-hex SHA-256 digest of a candidate string or path-to-content mapping."""
    if isinstance(payload, str):
        raw = payload
    else:
        raw = json.dumps(dict(sorted(payload.items())), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8", errors="surrogatepass")).hexdigest()
