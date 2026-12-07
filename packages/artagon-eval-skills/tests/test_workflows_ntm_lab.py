"""NTM lab family inference and native compatibility normalization."""

from __future__ import annotations

import pytest
from expression import NOTHING, Error, Ok, Some
from hypothesis import given, strategies as st

from artagon_eval_core.domain.auth import ApiKeyAuth, FiniteBudget, SubscriptionAuth
from artagon_eval_core.domain.primitives import ArmId
from artagon_eval_core.domain.protocol import ArmSpec
from artagon_eval_skills.workflows.native_compat import (
    NativeCase,
    NativeResult,
    normalize_case,
    normalize_result,
)
from artagon_eval_skills.workflows.ntm_lab import LabComparison, LabExperiment, LabPair, ntm_lab


def _pair(task: str, family: str, value: float, *, context: str = "context") -> LabPair:
    return LabPair(
        task_id=task,
        family=family,
        baseline_score=Some(0.0),
        candidate_score=Some(value),
        baseline_context="context",
        candidate_context=context,
        baseline_model="model",
        candidate_model="model",
        audit="clean",
    )


def _experiment(*, api_key: bool = False) -> LabExperiment:
    auth = (
        ApiKeyAuth(api_key_ref="synthetic", budget=FiniteBudget(max_tokens=Some(1)))
        if api_key
        else SubscriptionAuth()
    )
    return LabExperiment(
        seed=69,
        arms=(ArmSpec(arm_id=ArmId("base"), harness="codex", auth=auth),),
        comparisons=(
            LabComparison(
                comparison_id="paired",
                pairs=(
                    _pair("task-a", "family-a", 1.0),
                    _pair("task-b", "family-a", 1.0),
                    _pair("task-c", "family-b", 0.0),
                    _pair("task-d", "family-c", 1.0, context="other"),
                ),
            ),
            LabComparison(comparison_id="single-family", pairs=(_pair("task-z", "family-z", 1.0),)),
        ),
    )


def test_lab_counts_matching_families_and_corrects_all_comparisons() -> None:
    first = ntm_lab(_experiment(), env={})
    assert first == ntm_lab(_experiment(), env={})
    assert isinstance(first, Ok)
    paired, single = first.ok.comparisons
    assert paired.inference.lift == 0.5
    assert paired.inference.paired_families == 2
    assert paired.inference.health.usable == 3
    assert paired.inference.health.mismatched_context == 1
    assert paired.inference.confidence_interval is not None
    assert paired.holm_p_value >= paired.inference.p_value
    assert single.inference.confidence_interval is None


@pytest.mark.property
@given(st.booleans(), st.text(alphabet="abcd0123", min_size=1))
def test_ntm_billing_guard(api_key: bool, value: str) -> None:
    env = {} if api_key else {"ANTHROPIC_API_KEY": value}
    result = ntm_lab(_experiment(api_key=api_key), env=env)
    assert isinstance(result, Error)
    assert result.error.exit_code == 4


@pytest.mark.parametrize(
    ("native", "canonical"), [(" DEVELOPMENT ", "train"), ("selection", "val"), ("holdout", "test")]
)
@pytest.mark.parametrize("model", [None, " DEFAULT ", "auto", ""])
def test_native_compatibility(native: str, canonical: str, model: str | None) -> None:
    case = normalize_case(NativeCase(task_id="task", prompt="test prompt", split=native))
    assert isinstance(case, Ok)
    assert case.ok.split == canonical
    result = normalize_result(
        NativeResult(lane_id="codex", task_id="task", split=native, model=model, score=0.5)
    )
    assert isinstance(result, Ok)
    assert result.ok.model is NOTHING
    assert result.ok.split == canonical
