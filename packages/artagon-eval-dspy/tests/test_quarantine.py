"""Tests for train/val quarantine: holdout absence, immutability, rejections, and properties."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Literal

import pytest
from expression import Error, Ok, Some
from hypothesis import given, strategies as st
from pydantic import ValidationError

from artagon_eval_core.domain.errors import EvalError, EvalResult, NormativeExitCode
from artagon_eval_core.plugins.contracts import QuarantinedOptimizerCorpus, QuarantinedTaskItem
from artagon_eval_dspy.quarantine import (
    QuarantinedDatasetView,
    build_quarantined_view,
    quarantine_skillopt_tasks,
)

FIXTURE: Path = Path(__file__).parent / "fixtures" / "gepa" / "sample_tasks.skillopt.json"
HOLDOUT_PROMPT = "Verify holdout check C without mutations."
HOLDOUT_ID = "sample-skill-03"
ID_STRATEGY = st.from_regex(r"[a-z][a-z0-9-]{0,10}", fullmatch=True)


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _item(task_id: str, split: Literal["train", "val"], prompt: str) -> QuarantinedTaskItem:
    return QuarantinedTaskItem(
        task_id=task_id,
        split=split,
        prompt=prompt,
        expected_output="out",
        expectations=("Includes out",),
        content_sha256=_digest(task_id),
    )


def _corpus(
    train: tuple[QuarantinedTaskItem, ...],
    val: tuple[QuarantinedTaskItem, ...],
) -> QuarantinedOptimizerCorpus:
    return QuarantinedOptimizerCorpus(
        skill_id="demo-skill",
        train_tasks=train,
        val_tasks=val,
        test_quarantined_count=1,
        test_digest_sha256="a" * 64,
    )


def _row(task_id: str, split: str, prompt: str) -> dict[str, object]:
    return {
        "task_id": task_id,
        "split": split,
        "prompt": prompt,
        "expected_output": "out",
        "expectations": ["Includes out"],
    }


def _payload(rows: list[dict[str, object]]) -> bytes:
    body: dict[str, object] = {
        "format": "skillopt-tasks/v1",
        "skill_name": "demo-skill",
        "contract_version": "artagon/skill-evals/v2",
        "tasks": rows,
    }
    return json.dumps(body).encode("utf-8")


def _ok[T](result: EvalResult[T]) -> T:
    assert isinstance(result, Ok)
    return result.ok


def _err[T](result: EvalResult[T]) -> EvalError:
    assert isinstance(result, Error)
    return result.error


def _fixture_corpus() -> QuarantinedOptimizerCorpus:
    return _ok(quarantine_skillopt_tasks(FIXTURE.read_bytes()))


def test_fixture_load_yields_train_val_and_counted_holdout() -> None:
    corpus = _fixture_corpus()
    assert len(corpus.train_tasks) == 1
    assert len(corpus.val_tasks) == 1
    assert corpus.test_quarantined_count == 1


def test_holdout_content_absent_from_corpus_and_view() -> None:
    corpus = _fixture_corpus()
    view = _ok(build_quarantined_view(corpus))
    for payload in (corpus.model_dump_json(), view.model_dump_json()):
        assert HOLDOUT_PROMPT not in payload
        assert HOLDOUT_ID not in payload


def test_view_test_executions_is_zero() -> None:
    view = _ok(build_quarantined_view(_fixture_corpus()))
    assert view.test_executions == 0


def test_view_has_no_field_able_to_hold_a_test_case() -> None:
    test_keys = {key for key in QuarantinedDatasetView.model_fields if "test" in key}
    assert test_keys == {"test_quarantined_count", "test_digest_sha256", "test_executions"}


def test_view_is_immutable_and_structurally_plain() -> None:
    view = _ok(build_quarantined_view(_fixture_corpus()))
    with pytest.raises(ValidationError):
        view.skill_id = "other-skill"
    assert type(view.visible_task_ids).__name__ == "HashTrieSet"
    assert isinstance(view.train, tuple)
    assert isinstance(view.val, tuple)
    for name in QuarantinedDatasetView.model_fields:
        assert not isinstance(getattr(view, name), (dict, list, set))


def test_duplicate_task_id_across_splits_is_rejected() -> None:
    corpus = _corpus(
        (_item("t1", "train", "Prompt one"),),
        (_item("t1", "val", "Prompt two"),),
    )
    err = _err(build_quarantined_view(corpus))
    assert err.exit_code == NormativeExitCode.DATA_SPLIT_ERROR


def test_same_prompt_in_train_and_val_is_rejected() -> None:
    corpus = _corpus(
        (_item("t1", "train", "Same prompt"),),
        (_item("v1", "val", "Same prompt"),),
    )
    err = _err(build_quarantined_view(corpus))
    assert err.exit_code == NormativeExitCode.DATA_SPLIT_ERROR
    assert err.reason_code == "cross_split_prompt_overlap"


def test_train_labelled_item_in_val_is_rejected() -> None:
    corpus = _corpus(
        (_item("t1", "train", "Prompt one"),),
        (_item("v1", "train", "Prompt two"),),
    )
    err = _err(build_quarantined_view(corpus))
    assert err.exit_code == NormativeExitCode.DATA_SPLIT_ERROR


def test_digest_mismatch_is_isolation_tamper() -> None:
    corpus = _fixture_corpus()
    err = _err(build_quarantined_view(corpus, expected_test_digest=Some("0" * 64)))
    assert err.exit_code == NormativeExitCode.ISOLATION_TAMPER


def test_matching_digest_is_admitted() -> None:
    corpus = _fixture_corpus()
    view = _ok(build_quarantined_view(corpus, expected_test_digest=Some(corpus.test_digest_sha256)))
    assert view.test_quarantined_count == 1


def test_holdout_overlapping_visible_prompt_is_tamper() -> None:
    payload = _payload(
        [
            _row("t1", "train", "Shared prompt"),
            _row("v1", "val", "Val prompt"),
            _row("h1", "holdout", "Shared prompt"),
        ]
    )
    err = _err(quarantine_skillopt_tasks(payload))
    assert err.exit_code == NormativeExitCode.ISOLATION_TAMPER
    assert err.reason_code == "holdout_overlaps_visible_split"


def test_payload_without_test_tasks_is_split_error() -> None:
    payload = _payload([_row("t1", "train", "Prompt one"), _row("v1", "val", "Prompt two")])
    err = _err(quarantine_skillopt_tasks(payload))
    assert err.exit_code == NormativeExitCode.DATA_SPLIT_ERROR


def test_malformed_json_is_schema_usage_error() -> None:
    err = _err(quarantine_skillopt_tasks(b"{not json"))
    assert err.exit_code == NormativeExitCode.SCHEMA_USAGE


def test_unknown_split_label_is_split_error() -> None:
    payload = _payload(
        [
            _row("t1", "train", "Prompt one"),
            _row("v1", "val", "Prompt two"),
            _row("b1", "bogus", "Prompt three"),
        ]
    )
    err = _err(quarantine_skillopt_tasks(payload))
    assert err.exit_code == NormativeExitCode.DATA_SPLIT_ERROR


def test_test_split_cannot_be_represented_in_optimizer_item() -> None:
    with pytest.raises(ValidationError):
        _ = QuarantinedTaskItem(
            task_id="h1",
            split="test",
            prompt="Holdout prompt",
            expected_output="out",
            expectations=("Includes out",),
            content_sha256=_digest("h1"),
        )


@pytest.mark.property
@given(
    ids=st.lists(ID_STRATEGY, min_size=2, max_size=8, unique=True),
)
def test_disjoint_splits_always_admitted(ids: list[str]) -> None:
    half = len(ids) // 2
    train = tuple(_item(t, "train", f"Task {t} prompt") for t in ids[:half])
    val = tuple(_item(v, "val", f"Task {v} prompt") for v in ids[half:])
    view = _ok(build_quarantined_view(_corpus(train, val)))
    assert view.test_executions == 0
    assert set(view.visible_task_ids) == set(ids)


@pytest.mark.property
@given(
    ids=st.lists(ID_STRATEGY, min_size=2, max_size=8, unique=True),
    spaces=st.integers(min_value=1, max_value=4),
)
def test_whitespace_variant_prompt_overlap_always_rejected(ids: list[str], spaces: int) -> None:
    half = len(ids) // 2
    gap = " " * spaces
    train = tuple(_item(t, "train", f"Check {t} now") for t in ids[:half])
    collide = f"Check{gap}{ids[0]}{gap}now"
    val = (
        _item(ids[half], "val", collide),
        *(_item(v, "val", f"Task {v} prompt") for v in ids[half + 1 :]),
    )
    err = _err(build_quarantined_view(_corpus(train, val)))
    assert err.exit_code == NormativeExitCode.DATA_SPLIT_ERROR
