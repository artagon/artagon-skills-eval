"""Train/val/test split typestates and holdout quarantine (pure, zero I/O)."""

from __future__ import annotations

import hashlib
from collections import Counter
from typing import Annotated, ClassVar, Literal, Self

from expression import NOTHING, Error, Ok
from pydantic import Field, StringConstraints, model_validator

from artagon_eval_core.domain.errors import EvalError, EvalResult, SplitDataError
from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.primitives import (
    SAFE_ID_PATTERN,
    NonEmptyStr,
    NonNegInt,
    RelativeRepoPath,
    SafeId,
    Sha256Hex,
    TaskId,
    TaskSplit,
    parse_task_split,
    static_redacted_literal,
)
from artagon_eval_core.domain.types import FrozenModel

__all__ = [
    "EvalCase",
    "ProtocolTaskSpec",
    "QuarantinedSuiteSplit",
    "SafeTaskId",
    "SplitPartition",
    "TestEvalCase",
    "TrainEvalCase",
    "ValEvalCase",
    "has_duplicate_ids",
    "holdout_split_digest",
    "normalize_task_split",
    "partition_cases",
    "quarantine_split",
]

SafeTaskId = Annotated[TaskId, StringConstraints(pattern=SAFE_ID_PATTERN)]


def _split_error(_raw: tuple[str, str]) -> EvalError:
    return SplitDataError(
        reason_code="invalid_task_split",
        message=static_redacted_literal(
            "Unknown task split; expected train|development|val|selection|test|holdout"
        ),
    )


def _duplicate_error() -> EvalError:
    return SplitDataError(
        reason_code="duplicate_task_id",
        message=static_redacted_literal("Duplicate task_id across eval splits"),
    )


def normalize_task_split(raw: object) -> EvalResult[TaskSplit]:
    """Normalize split aliases, mapping failures to SplitDataError (exit 65)."""
    return parse_task_split(raw).map_error(_split_error)


class _EvalCaseFields(FrozenModel):
    task_id: SafeTaskId
    prompt: NonEmptyStr
    expected_output: NullableOption[NonEmptyStr] = NOTHING
    expectations: tuple[NonEmptyStr, ...] = ()
    content_sha256: Sha256Hex


class TrainEvalCase(_EvalCaseFields):
    """Optimizer-visible development case."""

    split: Literal["train"] = "train"


class ValEvalCase(_EvalCaseFields):
    """Optimizer-visible selection case."""

    split: Literal["val"] = "val"


class TestEvalCase(_EvalCaseFields):
    """Holdout case; never representable inside a QuarantinedSuiteSplit."""

    __test__: ClassVar[bool] = False
    split: Literal["test"] = "test"


EvalCase = Annotated[TrainEvalCase | ValEvalCase | TestEvalCase, Field(discriminator="split")]


class ProtocolTaskSpec(FrozenModel):
    """Campaign protocol task; `split` stays NOTHING unless the protocol declares one."""

    task_id: SafeTaskId
    prompt: NonEmptyStr
    family: NullableOption[SafeId] = NOTHING
    split: NullableOption[TaskSplit] = NOTHING
    fixture_path: NullableOption[RelativeRepoPath] = NOTHING
    fixture_sha256: NullableOption[Sha256Hex] = NOTHING
    verifier_cmd: tuple[str, ...] = ()
    verifier_path: NullableOption[RelativeRepoPath] = NOTHING
    verifier_sha256: NullableOption[Sha256Hex] = NOTHING
    rubric: NullableOption[NonEmptyStr] = NOTHING


def has_duplicate_ids(task_ids: tuple[str, ...]) -> bool:
    return any(count > 1 for count in Counter(task_ids).values())


class SplitPartition(FrozenModel):
    """Disjoint split partition with globally unique task ids."""

    train: tuple[TrainEvalCase, ...] = ()
    val: tuple[ValEvalCase, ...] = ()
    test: tuple[TestEvalCase, ...] = ()

    @model_validator(mode="after")
    def _unique_task_ids(self) -> Self:
        if has_duplicate_ids(self.all_task_ids()):
            msg = "duplicate task_id across splits"
            raise ValueError(msg)
        return self

    def all_task_ids(self) -> tuple[str, ...]:
        return (
            tuple(c.task_id for c in self.train)
            + tuple(c.task_id for c in self.val)
            + tuple(c.task_id for c in self.test)
        )


class QuarantinedSuiteSplit(FrozenModel):
    """Optimizer-facing split that structurally holds zero TestEvalCase values."""

    train_cases: tuple[TrainEvalCase, ...] = ()
    val_cases: tuple[ValEvalCase, ...] = ()
    test_quarantined_count: NonNegInt
    test_digest_sha256: Sha256Hex
    test_executions: Literal[0] = 0


def holdout_split_digest(cases: tuple[TestEvalCase, ...]) -> str:
    """Deterministic order-independent SHA-256 digest over holdout ids and content hashes."""
    lines = sorted(f"{c.task_id}\t{c.content_sha256}" for c in cases)
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def partition_cases(cases: tuple[EvalCase, ...]) -> EvalResult[SplitPartition]:
    """Partition cases by split, rejecting duplicate task ids with SplitDataError."""
    if has_duplicate_ids(tuple(c.task_id for c in cases)):
        return Error(_duplicate_error())
    return Ok(
        SplitPartition(
            train=tuple(c for c in cases if isinstance(c, TrainEvalCase)),
            val=tuple(c for c in cases if isinstance(c, ValEvalCase)),
            test=tuple(c for c in cases if isinstance(c, TestEvalCase)),
        )
    )


def quarantine_split(partition: SplitPartition) -> EvalResult[QuarantinedSuiteSplit]:
    """Drop holdout cases, keeping only their count and digest for later audit."""
    if has_duplicate_ids(partition.all_task_ids()):
        return Error(_duplicate_error())
    return Ok(
        QuarantinedSuiteSplit(
            train_cases=partition.train,
            val_cases=partition.val,
            test_quarantined_count=len(partition.test),
            test_digest_sha256=holdout_split_digest(partition.test),
        )
    )
