"""Subscription-LM candidate evaluator and reflective proposer over the quarantined view."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from expression import Error, Ok
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import PositiveInt
from artagon_eval_core.plugins.contracts import QuarantinedTaskItem
from artagon_eval_dspy.dspy_module import (
    MAX_CANDIDATE_BYTES,
    CandidateScores,
    PromptProgram,
    SkillDocument,
)
from artagon_eval_dspy.lm_engine import LmCompletion
from artagon_eval_dspy.quarantine import QuarantinedDatasetView

__all__ = [
    "OBJECTIVES",
    "LmTaskEvaluator",
    "ReflectiveLmProposer",
    "brevity_score",
    "score_response",
    "unfence_candidate",
]

OBJECTIVES: Final[tuple[str, str, str]] = ("val_accuracy", "train_accuracy", "brevity")
_TARGET_PREFIXES: Final[tuple[str, ...]] = ("includes ", "contains ", "mentions ")


def _target_text(raw: str) -> str:
    text = raw.strip().casefold()
    for prefix in _TARGET_PREFIXES:
        if text.startswith(prefix):
            return text.removeprefix(prefix).strip()
    return text


def score_response(task: QuarantinedTaskItem, response: str) -> float:
    """Fraction of expected-output and expectation targets found in the response (in [0, 1])."""
    haystack = response.casefold()
    targets = tuple(
        t for t in (_target_text(task.expected_output), *map(_target_text, task.expectations)) if t
    )
    if not targets:
        return 0.0
    return sum(1 for target in targets if target in haystack) / len(targets)


def brevity_score(candidate: SkillDocument) -> float:
    """1.0 for an empty document down to 0.0 at the candidate byte ceiling."""
    size = len(candidate.render().encode("utf-8"))
    return max(0.0, 1.0 - size / MAX_CANDIDATE_BYTES)


def unfence_candidate(reply: str) -> str:
    """Unwrap one Markdown fence around a frontmatter document; idempotent on its own output."""
    text = reply.strip()
    lines = text.split("\n")
    if len(lines) >= 2 and lines[0].startswith("```") and lines[-1].strip() == "```":
        inner = "\n".join(lines[1:-1]).strip()
        text = inner if inner.startswith("---") else text
    return text + "\n"


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


@dataclass(frozen=True, slots=True)
class LmTaskEvaluator:
    """One budgeted LM launch per visible task; never receives or runs a holdout case."""

    lm: LmCompletion

    def _score(
        self, program: PromptProgram, candidate: SkillDocument, task: QuarantinedTaskItem
    ) -> EvalResult[float]:
        prompt = program.task_prompt(candidate, task)
        return self.lm.complete(prompt).map(lambda text: score_response(task, text))

    def evaluate(
        self, program: PromptProgram, candidate: SkillDocument, view: QuarantinedDatasetView
    ) -> EvalResult[CandidateScores]:
        train: list[float] = []
        val: list[float] = []
        failed: list[str] = []
        for task in view.tasks:
            scored = self._score(program, candidate, task)
            if isinstance(scored, Error):
                return Error(scored.error)
            if task.split == "train":
                train.append(scored.ok)
                if scored.ok < 1.0:
                    failed.append(task.task_id)
            else:
                val.append(scored.ok)
        scores = HashTrieMap(
            {
                "val_accuracy": _mean(val),
                "train_accuracy": _mean(train),
                "brevity": brevity_score(candidate),
            }
        )
        return Ok(CandidateScores(scores=scores, failed_train_ids=tuple(failed)))


@dataclass(frozen=True, slots=True)
class ReflectiveLmProposer:
    """GEPA-style reflective mutation: one subscription LM launch per requested variant."""

    lm: LmCompletion
    variants: PositiveInt = 2

    def propose(
        self, program: PromptProgram, view: QuarantinedDatasetView, seed_scores: CandidateScores
    ) -> EvalResult[tuple[str, ...]]:
        proposals: list[str] = []
        for variant in range(self.variants):
            prompt = program.reflection_prompt(view, seed_scores, variant)
            reply = self.lm.complete(prompt)
            if isinstance(reply, Error):
                return Error(reply.error)
            proposals.append(unfence_candidate(reply.ok))
        return Ok(tuple(proposals))
