"""Immutable train/val optimizer view; holdout cases survive only as a count and a digest."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from typing import Literal, Self

from expression import NOTHING, Error, Ok, Option, Some
from pydantic import Field, ValidationError, model_validator
from rpds import HashTrieSet

from artagon_eval_core.domain.errors import (
    EvalError,
    EvalResult,
    IsolationTamperError,
    SchemaUsageError,
    SplitDataError,
)
from artagon_eval_core.domain.primitives import (
    NonEmptyStr,
    PositiveInt,
    SafeId,
    Sha256Hex,
    SkillId,
    TaskId,
    static_redacted_literal,
)
from artagon_eval_core.domain.splits import TestEvalCase, holdout_split_digest, normalize_task_split
from artagon_eval_core.domain.types import FrozenModel, PersistentSet
from artagon_eval_core.plugins.contracts import QuarantinedOptimizerCorpus, QuarantinedTaskItem

__all__ = [
    "QuarantinedDatasetView",
    "build_quarantined_view",
    "quarantine_skillopt_tasks",
    "task_content_sha256",
]


def task_content_sha256(prompt: str) -> Sha256Hex:
    """Whitespace-normalized prompt digest used for cross-split overlap detection."""
    return hashlib.sha256(" ".join(prompt.split()).encode("utf-8")).hexdigest()


def _split_error(reason_code: str) -> EvalError:
    return SplitDataError(
        reason_code=reason_code,
        message=static_redacted_literal("Optimizer corpus violates train/val quarantine"),
    )


def _tamper_error(reason_code: str) -> EvalError:
    return IsolationTamperError(
        reason_code=reason_code,
        message=static_redacted_literal("Holdout quarantine integrity check failed"),
    )


class QuarantinedDatasetView(FrozenModel):
    """Optimizer-visible tasks; holdout tasks are structurally absent (no field can hold them)."""

    skill_id: SkillId
    train: tuple[QuarantinedTaskItem, ...] = Field(min_length=1)
    val: tuple[QuarantinedTaskItem, ...] = Field(min_length=1)
    visible_task_ids: PersistentSet[str]
    test_quarantined_count: PositiveInt
    test_digest_sha256: Sha256Hex
    test_executions: Literal[0] = 0

    @model_validator(mode="after")
    def _validate_partition(self) -> Self:
        if any(task.split != "train" for task in self.train) or any(
            task.split != "val" for task in self.val
        ):
            msg = "train/val tuples must only hold their own split"
            raise ValueError(msg)
        ids = tuple(task.task_id for task in self.tasks)
        if len(frozenset(ids)) != len(ids) or frozenset(ids) != frozenset(self.visible_task_ids):
            msg = "visible_task_ids must equal the unique train/val task ids"
            raise ValueError(msg)
        return self

    @property
    def tasks(self) -> tuple[QuarantinedTaskItem, ...]:
        return (*self.train, *self.val)


def _labels_ok(corpus: QuarantinedOptimizerCorpus) -> bool:
    return all(t.split == "train" for t in corpus.train_tasks) and all(
        t.split == "val" for t in corpus.val_tasks
    )


def _ids_unique(corpus: QuarantinedOptimizerCorpus) -> bool:
    ids = tuple(t.task_id for t in (*corpus.train_tasks, *corpus.val_tasks))
    return len(frozenset(ids)) == len(ids)


def _disjoint(
    corpus: QuarantinedOptimizerCorpus, key: Callable[[QuarantinedTaskItem], str]
) -> bool:
    train_keys = frozenset(key(t) for t in corpus.train_tasks)
    return not any(key(t) in train_keys for t in corpus.val_tasks)


def _prompt_key(task: QuarantinedTaskItem) -> str:
    return task_content_sha256(task.prompt)


def _digest_key(task: QuarantinedTaskItem) -> str:
    return task.content_sha256


def _overlap_reason(corpus: QuarantinedOptimizerCorpus) -> Option[str]:
    checks: tuple[tuple[bool, str], ...] = (
        (_labels_ok(corpus), "split_label_mismatch"),
        (_ids_unique(corpus), "duplicate_task_id"),
        (_disjoint(corpus, _prompt_key), "cross_split_prompt_overlap"),
        (_disjoint(corpus, _digest_key), "cross_split_content_overlap"),
    )
    return next((Some(reason) for ok, reason in checks if not ok), NOTHING)


def _check_digest(
    corpus: QuarantinedOptimizerCorpus, expected: Option[Sha256Hex]
) -> EvalResult[QuarantinedOptimizerCorpus]:
    match expected:
        case Some(digest) if digest != corpus.test_digest_sha256:
            return Error(_tamper_error("holdout_digest_mismatch"))
        case _:
            return Ok(corpus)


def _view(corpus: QuarantinedOptimizerCorpus) -> EvalResult[QuarantinedDatasetView]:
    try:
        return Ok(
            QuarantinedDatasetView(
                skill_id=corpus.skill_id,
                train=corpus.train_tasks,
                val=corpus.val_tasks,
                visible_task_ids=HashTrieSet(
                    t.task_id for t in (*corpus.train_tasks, *corpus.val_tasks)
                ),
                test_quarantined_count=corpus.test_quarantined_count,
                test_digest_sha256=corpus.test_digest_sha256,
            )
        )
    except ValidationError:
        return Error(_split_error("quarantine_view_invalid"))


def build_quarantined_view(
    corpus: QuarantinedOptimizerCorpus,
    *,
    expected_test_digest: Option[Sha256Hex] = NOTHING,
) -> EvalResult[QuarantinedDatasetView]:
    """Admit only disjoint train/val tasks; a holdout digest mismatch is isolation tamper."""
    match _overlap_reason(corpus):
        case Some(reason):
            return Error(_split_error(reason))
        case _:
            return _check_digest(corpus, expected_test_digest).bind(_view)


class _SkilloptRow(FrozenModel):
    task_id: SafeId
    split: NonEmptyStr
    task_family: str = ""
    prompt: NonEmptyStr
    expected_output: NonEmptyStr
    expectations: tuple[NonEmptyStr, ...] = Field(min_length=1)
    files: tuple[str, ...] = ()
    critical: bool = False


class _SkilloptPayload(FrozenModel):
    format: Literal["skillopt-tasks/v1"]
    skill_name: SkillId
    contract_version: NonEmptyStr
    tasks: tuple[_SkilloptRow, ...] = Field(min_length=1)


class _Partition(FrozenModel):
    visible: tuple[QuarantinedTaskItem, ...] = ()
    holdout: tuple[TestEvalCase, ...] = ()


def _admit_row(part: _Partition, row: _SkilloptRow) -> EvalResult[_Partition]:
    digest = task_content_sha256(row.prompt)

    def place(split: str) -> _Partition:
        if split == "test":
            case = TestEvalCase(
                task_id=TaskId(row.task_id), prompt=row.prompt, content_sha256=digest
            )
            return _Partition(visible=part.visible, holdout=(*part.holdout, case))
        item = QuarantinedTaskItem(
            task_id=row.task_id,
            split="train" if split == "train" else "val",
            prompt=row.prompt,
            expected_output=row.expected_output,
            expectations=row.expectations,
            content_sha256=digest,
        )
        return _Partition(visible=(*part.visible, item), holdout=part.holdout)

    return normalize_task_split(row.split).map(place)


def _holdout_disjoint(part: _Partition) -> EvalResult[_Partition]:
    visible_ids = frozenset(t.task_id for t in part.visible)
    visible_digests = frozenset(t.content_sha256 for t in part.visible)
    leaked = any(
        c.task_id in visible_ids or c.content_sha256 in visible_digests for c in part.holdout
    )
    return Error(_tamper_error("holdout_overlaps_visible_split")) if leaked else Ok(part)


def _corpus(skill_id: str, part: _Partition) -> EvalResult[QuarantinedOptimizerCorpus]:
    try:
        return Ok(
            QuarantinedOptimizerCorpus(
                skill_id=skill_id,
                train_tasks=tuple(t for t in part.visible if t.split == "train"),
                val_tasks=tuple(t for t in part.visible if t.split == "val"),
                test_quarantined_count=len(part.holdout),
                test_digest_sha256=holdout_split_digest(part.holdout),
            )
        )
    except ValidationError:
        return Error(_split_error("quarantine_incomplete"))


def _partition(rows: tuple[_SkilloptRow, ...]) -> EvalResult[_Partition]:
    part = _Partition()
    for row in rows:
        admitted = _admit_row(part, row)
        if isinstance(admitted, Error):
            return Error(admitted.error)
        part = admitted.ok
    return Ok(part)


def quarantine_skillopt_tasks(raw: bytes) -> EvalResult[QuarantinedOptimizerCorpus]:
    """Parse `skillopt-tasks/v1` JSON, dropping holdout rows to a count and an id/content digest."""
    try:
        payload = _SkilloptPayload.model_validate_json(raw)
    except ValidationError:
        return Error(
            SchemaUsageError(
                reason_code="invalid_skillopt_tasks",
                message=static_redacted_literal("Task payload failed strict schema validation"),
            )
        )
    ids = tuple(row.task_id for row in payload.tasks)
    if len(frozenset(ids)) != len(ids):
        return Error(_split_error("duplicate_task_id"))
    return (
        _partition(payload.tasks)
        .bind(_holdout_disjoint)
        .bind(lambda part: _corpus(payload.skill_name, part))
    )
