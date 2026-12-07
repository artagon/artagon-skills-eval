"""Property: offline injected search picks exactly the core Pareto winner, with zero launches."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest
from expression import NOTHING, Ok, Some
from hypothesis import HealthCheck, given, settings, strategies as st
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.pareto import ParetoCandidate, make_candidate_sha256, select_candidate
from artagon_eval_dspy.dspy_module import CandidateScores, PromptProgram, SkillDocument
from artagon_eval_dspy.gepa_runner import DEFAULT_POLICY, PATCH_FILENAME, RunnerComponents
from artagon_eval_dspy.lm_engine import LmCompletion
from artagon_eval_dspy.plugin import DSPyOptimizerAdapter, OptimizerMode
from artagon_eval_dspy.quarantine import QuarantinedDatasetView
from artagon_eval_dspy.receipts import RECEIPT_FILENAME

RUN = Path("/repo/scratch/skill-eval/camp-1")
_unit = st.floats(min_value=0.0, max_value=1.0, allow_nan=False)
_vector = st.tuples(_unit, _unit, _unit)


def _text(seed: str, index: int) -> str:
    return seed.replace("Answer briefly.", f"Answer briefly, variant {index}.")


@dataclass(frozen=True)
class _Proposer:
    texts: tuple[str, ...]

    def propose(
        self, program: PromptProgram, view: QuarantinedDatasetView, seed_scores: CandidateScores
    ) -> EvalResult[tuple[str, ...]]:
        return Ok(self.texts)


@dataclass(frozen=True)
class _Evaluator:
    table: dict[str, tuple[float, float, float]]

    def evaluate(
        self, program: PromptProgram, candidate: SkillDocument, view: QuarantinedDatasetView
    ) -> EvalResult[CandidateScores]:
        val, train, brevity = self.table[candidate.render()]
        scores = HashTrieMap({"val_accuracy": val, "train_accuracy": train, "brevity": brevity})
        return Ok(CandidateScores(scores=scores))


def _expected(texts: tuple[str, ...], vectors: tuple[tuple[float, float, float], ...]) -> int:
    candidates = tuple(
        ParetoCandidate(
            candidate_index=i,
            candidate_sha256=make_candidate_sha256(text),
            scores=HashTrieMap({"val_accuracy": v[0], "train_accuracy": v[1], "brevity": v[2]}),
        )
        for i, (text, v) in enumerate(zip(texts, vectors, strict=True))
    )
    selected = select_candidate(candidates, DEFAULT_POLICY)
    assert isinstance(selected, Ok)
    return selected.ok.map(lambda c: c.candidate_index).default_value(0)


@pytest.mark.property
@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])  # `kit` is stateless
@given(seed_vector=_vector, proposal_vectors=st.lists(_vector, min_size=1, max_size=4))
def test_offline_search_matches_core_pareto_selection(
    kit: SimpleNamespace,
    seed_vector: tuple[float, float, float],
    proposal_vectors: list[tuple[float, float, float]],
) -> None:
    texts = tuple(_text(kit.SEED_SKILL, i) for i in range(1, len(proposal_vectors) + 1))
    all_texts = (kit.SEED_SKILL, *texts)
    vectors = (seed_vector, *proposal_vectors)
    evaluator = _Evaluator(dict(zip(all_texts, vectors, strict=True)))

    def factory(mode: OptimizerMode, lm: LmCompletion) -> EvalResult[RunnerComponents]:
        return Ok(RunnerComponents(proposer=_Proposer(texts), evaluator=evaluator))

    sub, fs = kit.ScriptedSubprocess(), kit.seeded_fs()
    adapter = DSPyOptimizerAdapter(name="pydsp", ambient_env=kit.clean_env, components=factory)
    result = adapter.run_optimization(kit.make_request(), kit.make_deps(sub, fs))
    assert isinstance(result, Ok)
    receipt = result.ok
    assert sub.requests == []
    assert receipt.launches_used == 0
    assert receipt.test_executions == 0
    winner = _expected(all_texts, vectors)
    bundle = json.loads(fs.files[RUN / RECEIPT_FILENAME])
    assert bundle["pareto"]["selected_index"] == winner
    if winner == 0:
        assert receipt.promotion_status == "no_viable_candidate"
        assert receipt.candidate_sha256 == NOTHING
        assert RUN / PATCH_FILENAME not in fs.files
    else:
        assert receipt.promotion_status == "unpromoted_candidate"
        assert receipt.candidate_sha256 == Some(make_candidate_sha256(all_texts[winner]))
        assert RUN / PATCH_FILENAME in fs.files
