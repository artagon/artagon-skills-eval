"""Pareto facade: frozen policies and models plus pure dominance, frontier, and selection."""

from __future__ import annotations

from artagon_eval_core.domain.pareto_frontier import (
    CandidateSelector,
    FrontierSelector,
    build_pareto_frontier,
    compute_dominance,
    pareto_front,
    select_candidate,
    select_with_policy,
)
from artagon_eval_core.domain.pareto_policies import (
    OBJECTIVE_NAME_PATTERN,
    DominanceRelation,
    DominanceVerdict,
    EpsilonConstraintPolicy,
    FrontierType,
    HypervolumePolicy,
    KneePolicy,
    LexicographicPolicy,
    ObjectiveName,
    ParetoCandidate,
    ParetoFrontierSnapshot,
    ParetoPolicyKind,
    SelectionPolicy,
    TargetScope,
    make_candidate_sha256,
    policy_objectives,
)

__all__ = [
    "OBJECTIVE_NAME_PATTERN",
    "CandidateSelector",
    "DominanceRelation",
    "DominanceVerdict",
    "EpsilonConstraintPolicy",
    "FrontierSelector",
    "FrontierType",
    "HypervolumePolicy",
    "KneePolicy",
    "LexicographicPolicy",
    "ObjectiveName",
    "ParetoCandidate",
    "ParetoFrontierSnapshot",
    "ParetoPolicyKind",
    "SelectionPolicy",
    "TargetScope",
    "build_pareto_frontier",
    "compute_dominance",
    "make_candidate_sha256",
    "pareto_front",
    "policy_objectives",
    "select_candidate",
    "select_with_policy",
]
