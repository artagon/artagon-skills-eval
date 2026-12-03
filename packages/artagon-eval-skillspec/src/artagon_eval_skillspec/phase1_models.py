"""Frozen contracts and injectable ports for SkillSpec Phase-1 structured mutation search."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Final, Literal, Protocol

from expression import NOTHING, Ok
from pydantic import Field, StringConstraints

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.primitives import (
    EffortLevel,
    HarnessName,
    ModelId,
    NonNegInt,
    PositiveInt,
    RelativeRepoPath,
    SeedUint64,
    Sha256Hex,
    SkillId,
)
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_core.plugins.contracts import (
    AdapterRuntimeDeps,
    OptimizerReceipt,
    QuarantinedTaskItem,
)

Phase1Intent = Literal[
    "clarify_triggers", "tighten_boundaries", "ground_procedures", "harden_edge_cases"
]
PHASE1_INTENTS: Final[tuple[Phase1Intent, ...]] = (
    "clarify_triggers",
    "tighten_boundaries",
    "ground_procedures",
    "harden_edge_cases",
)

# SKILL.md bodies keep their exact bytes. Do not strip whitespace here.
SkillText = Annotated[str, StringConstraints(min_length=1)]
IntentStatus = Literal["scored", "rejected_unchanged", "rejected_invalid"]


class Phase1SearchConfig(FrozenModel):
    """Search knobs that the frozen `OptimizerRequest` contract does not carry."""

    repeats: PositiveInt = 3
    min_pooled_gain: PositiveInt = 3
    max_skill_bytes: PositiveInt = 262_144
    patch_filename: RelativeRepoPath = "candidate.patch"
    report_filename: RelativeRepoPath = "phase1-search.json"


class MutationRequest(FrozenModel):
    """Input to one operator. It holds the seed skill only and never any task content."""

    intent: Phase1Intent
    seed_skill_md: SkillText
    skill_id: SkillId
    seed: SeedUint64


class IntentMutatorPort(Protocol):
    """Produce one full candidate `SKILL.md` body for one Phase-1 operator."""

    @property
    def launch_cost(self) -> NonNegInt: ...

    def mutate(self, request: MutationRequest) -> EvalResult[str]: ...


class RepeatScoreRequest(FrozenModel):
    """One candidate-versus-seed repeat. The holdout split is structurally absent."""

    intent: Phase1Intent
    repeat_index: NonNegInt
    seed_skill_md: SkillText
    candidate_skill_md: SkillText
    skill_id: SkillId
    harness: HarnessName
    model: NullableOption[ModelId] = NOTHING
    effort: NullableOption[EffortLevel] = NOTHING
    seed: SeedUint64
    train_tasks: tuple[QuarantinedTaskItem, ...] = Field(min_length=1)
    val_tasks: tuple[QuarantinedTaskItem, ...] = Field(min_length=1)
    test_executions: Literal[0] = 0


class RepeatScore(FrozenModel):
    """Net task passes of the candidate over the seed for one repeat."""

    net_gain: int
    test_executions: Literal[0] = 0


class RepeatScorerPort(Protocol):
    """Injectable evaluator. Tests and offline runs supply a deterministic implementation."""

    def score_repeat(
        self, request: RepeatScoreRequest, deps: AdapterRuntimeDeps
    ) -> EvalResult[RepeatScore]: ...


@dataclass(frozen=True, slots=True)
class OfflinePlumbingScorer:
    """Offline scorer for wiring checks only. It measures nothing about skill quality."""

    def score_repeat(
        self, request: RepeatScoreRequest, deps: AdapterRuntimeDeps
    ) -> EvalResult[RepeatScore]:
        del deps
        return Ok(RepeatScore(net_gain=1 if request.candidate_skill_md.strip() else 0))


class IntentScore(FrozenModel):
    """Per-operator search evidence. It holds digests and gains and never any task content."""

    intent: Phase1Intent
    status: IntentStatus
    repeat_gains: tuple[int, ...] = ()
    candidate_sha256: NullableOption[Sha256Hex] = NOTHING


class Phase1SearchOutcome(FrozenModel):
    """Receipt plus the search evidence that `OptimizerReceipt` cannot carry."""

    receipt: OptimizerReceipt
    winning_intent: NullableOption[Phase1Intent] = NOTHING
    pooled_net_gain: NonNegInt = 0
    scores: tuple[IntentScore, ...]
