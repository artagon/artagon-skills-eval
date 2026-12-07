"""Harvest train and val trajectories, fence them as untrusted data, and sign them.

Holdout rows are rejected before any scrub, wrap, or signature. Every harvested record
is scrubbed, escaped, capped at 64 KiB, and bound to a `[ahe_provenance ...]` HMAC header.
"""

from __future__ import annotations

import re
from typing import Literal, Self

from expression import Error, Ok
from pydantic import Field, model_validator

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import (
    SAFE_ID_PATTERN,
    HmacKeyId,
    NonEmptyStr,
    NonNegInt,
    Sha256Hex,
    static_redacted_literal,
)
from artagon_eval_core.domain.splits import SafeTaskId, has_duplicate_ids, normalize_task_split
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_core.plugins.contracts import (
    AdapterRuntimeDeps,
    QuarantinedOptimizerCorpus,
    QuarantinedTaskItem,
)
from artagon_eval_skillopt._common import sha256_text, split_error, traverse
from artagon_eval_skillopt.asi import MAX_TRAJECTORY_BYTES, wrap_untrusted
from artagon_eval_skillopt.provenance import sign_block


class TrajectoryRow(FrozenModel):
    """One untrusted trajectory row. `task_id` and `split` are validated at harvest time."""

    task_id: str
    split: str
    text: str


class HarvestedTrajectory(FrozenModel):
    """A scrubbed, fenced, capped, and signed trajectory. A `test` split is unrepresentable."""

    task_id: SafeTaskId
    split: Literal["train", "val"]
    payload_sha256: Sha256Hex
    provenance_header: NonEmptyStr
    wrapped: str = Field(min_length=1)
    truncated: bool = False

    @model_validator(mode="after")
    def _bound_and_capped(self) -> Self:
        if len(self.wrapped.encode("utf-8")) > MAX_TRAJECTORY_BYTES:
            msg = "Fenced trajectory exceeds the 64 KiB cap"
            raise ValueError(msg)
        if sha256_text(self.wrapped) != self.payload_sha256:
            msg = "Payload digest does not bind the fenced trajectory"
            raise ValueError(msg)
        return self

    def render(self) -> str:
        """Return the header line followed by the fenced block, as sent to the gateway."""
        return f"{self.provenance_header}\n{self.wrapped}"


class HarvestBatch(FrozenModel):
    """Optimizer-visible batch. It holds zero holdout rows and records zero test executions."""

    records: tuple[HarvestedTrajectory, ...] = Field(min_length=1)
    train_count: NonNegInt
    val_count: NonNegInt
    test_executions: Literal[0] = 0

    def render(self) -> str:
        return "\n".join(record.render() for record in self.records)


def _accepted_split(raw: str) -> EvalResult[Literal["train", "val"]]:
    normalized = normalize_task_split(raw)
    if isinstance(normalized, Error):
        return Error(normalized.error)
    if normalized.ok == "test":
        return Error(
            split_error(
                "holdout_quarantined",
                static_redacted_literal("Holdout rows are forbidden in harvested trajectories"),
            )
        )
    return Ok(normalized.ok)


def _accepted_task_id(raw: str) -> EvalResult[str]:
    if re.fullmatch(SAFE_ID_PATTERN, raw) is None:
        return Error(
            split_error(
                "invalid_trajectory_task_id",
                static_redacted_literal("Invalid trajectory task identifier"),
            )
        )
    return Ok(raw)


def harvest_row(
    deps: AdapterRuntimeDeps, key_id: HmacKeyId, row: TrajectoryRow
) -> EvalResult[HarvestedTrajectory]:
    """Reject holdout rows, then scrub, fence, cap, and sign one trajectory."""

    def sign(task_id: str, split: Literal["train", "val"]) -> EvalResult[HarvestedTrajectory]:
        wrapped, truncated = wrap_untrusted(deps.scrubber.scrub(row.text))
        signed = sign_block(deps.custody, key_id, task_id=task_id, split=split, block=wrapped)
        return signed.map(
            lambda tag: HarvestedTrajectory(
                task_id=tag.task_id,
                split=split,
                payload_sha256=tag.payload_sha256,
                provenance_header=tag.header_line,
                wrapped=wrapped,
                truncated=truncated,
            )
        )

    return _accepted_split(row.split).bind(
        lambda split: _accepted_task_id(row.task_id).bind(lambda task_id: sign(task_id, split))
    )


def _batch(records: tuple[HarvestedTrajectory, ...]) -> EvalResult[HarvestBatch]:
    if not records or has_duplicate_ids(tuple(record.task_id for record in records)):
        return Error(
            split_error(
                "invalid_trajectory_batch",
                static_redacted_literal("Trajectory batch is empty or repeats a task identifier"),
            )
        )
    return Ok(
        HarvestBatch(
            records=records,
            train_count=sum(1 for record in records if record.split == "train"),
            val_count=sum(1 for record in records if record.split == "val"),
        )
    )


def harvest_rows(
    deps: AdapterRuntimeDeps, key_id: HmacKeyId, rows: tuple[TrajectoryRow, ...]
) -> EvalResult[HarvestBatch]:
    """Harvest every row or nothing: one holdout or malformed row rejects the whole batch."""
    for row in rows:
        split = _accepted_split(row.split)
        task_id = _accepted_task_id(row.task_id)
        if isinstance(split, Error):
            return Error(split.error)
        if isinstance(task_id, Error):
            return Error(task_id.error)
    if has_duplicate_ids(tuple(row.task_id for row in rows)):
        return Error(
            split_error(
                "invalid_trajectory_batch",
                static_redacted_literal("Trajectory batch repeats a task identifier"),
            )
        )
    return traverse(rows, lambda row: harvest_row(deps, key_id, row)).bind(_batch)


def _task_text(task: QuarantinedTaskItem) -> str:
    expectations = "\n".join(f"- {item}" for item in task.expectations)
    return (
        f"prompt:\n{task.prompt}\n\nexpected_output:\n{task.expected_output}\n\n"
        f"expectations:\n{expectations}"
    )


def corpus_rows(corpus: QuarantinedOptimizerCorpus) -> tuple[TrajectoryRow, ...]:
    """Project the quarantined corpus (train and val only by construction) onto rows."""
    return tuple(
        TrajectoryRow(task_id=task.task_id, split=task.split, text=_task_text(task))
        for task in (*corpus.train_tasks, *corpus.val_tasks)
    )


def _corpus_labels_match(corpus: QuarantinedOptimizerCorpus) -> bool:
    return all(task.split == "train" for task in corpus.train_tasks) and all(
        task.split == "val" for task in corpus.val_tasks
    )


def _cross_split_overlap(corpus: QuarantinedOptimizerCorpus) -> bool:
    train_prompts = frozenset(" ".join(task.prompt.split()) for task in corpus.train_tasks)
    val_prompts = frozenset(" ".join(task.prompt.split()) for task in corpus.val_tasks)
    train_content = frozenset(task.content_sha256 for task in corpus.train_tasks)
    val_content = frozenset(task.content_sha256 for task in corpus.val_tasks)
    all_ids = tuple(task.task_id for task in (*corpus.train_tasks, *corpus.val_tasks))
    return bool(
        train_prompts & val_prompts or train_content & val_content or has_duplicate_ids(all_ids)
    )


def harvest_corpus(
    deps: AdapterRuntimeDeps, key_id: HmacKeyId, corpus: QuarantinedOptimizerCorpus
) -> EvalResult[HarvestBatch]:
    """Harvest signed trajectories for every train and val task of the corpus."""
    if not _corpus_labels_match(corpus):
        return Error(
            split_error(
                "trajectory_split_mismatch",
                static_redacted_literal("Trajectory split does not match its corpus partition"),
            )
        )
    if _cross_split_overlap(corpus):
        return Error(
            split_error(
                "cross_split_overlap",
                static_redacted_literal("Train and validation tasks overlap"),
            )
        )
    return harvest_rows(deps, key_id, corpus_rows(corpus))
