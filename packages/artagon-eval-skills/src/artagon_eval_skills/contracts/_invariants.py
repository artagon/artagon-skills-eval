"""Pure v2 split, task-family, and holdout-contamination invariants for eval suites."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from expression import Error, Ok

from artagon_eval_core.domain.errors import (
    EvalError,
    EvalResult,
    IsolationTamperError,
    SplitDataError,
)
from artagon_eval_core.domain.primitives import TaskSplit, static_redacted_literal

__all__ = [
    "SplitRecord",
    "case_digest",
    "check_split_invariants",
    "normalize_prompt_text",
    "query_digest",
    "task_id",
]

type RecordKind = Literal["case", "trigger"]


@dataclass(frozen=True, slots=True)
class SplitRecord:
    """Projection of one suite row onto the facts that split invariants inspect."""

    kind: RecordKind
    split: TaskSplit | None
    task_family: str | None
    digest: str


def task_id(skill: str, case_id: int | str) -> str:
    """Keep numeric adapter ids (`skill-01`) and legacy string ids (`skill-x`)."""
    return f"{skill}-{case_id:02d}" if isinstance(case_id, int) else f"{skill}-{case_id}"


def normalize_prompt_text(prompt: str) -> str:
    return " ".join(prompt.split())


def case_digest(prompt: str, fixture_sha256: str) -> str:
    """sha256(normalized prompt + NUL + fixture digest), matching the v2 disjointness rule."""
    payload = f"{normalize_prompt_text(prompt)}\0{fixture_sha256}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def query_digest(query: str) -> str:
    payload = f"{normalize_prompt_text(query)}\0"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _split_error(reason_code: str) -> EvalError:
    return SplitDataError(
        reason_code=reason_code,
        message=static_redacted_literal("Eval suite violates v2 split or task_family rules"),
    )


def _contamination_error() -> EvalError:
    return IsolationTamperError(
        reason_code="holdout_split_contaminated",
        message=static_redacted_literal("Eval content overlaps across train/val/test splits"),
    )


def _check_required(records: Iterable[SplitRecord]) -> EvalResult[None]:
    for record in records:
        if record.split is None:
            return Error(_split_error("missing_task_split"))
        if record.kind == "case" and record.task_family is None:
            return Error(_split_error("missing_task_family"))
    return Ok(None)


def _check_family_leaks(records: Iterable[SplitRecord]) -> EvalResult[None]:
    seen: dict[str, TaskSplit] = {}
    for record in records:
        if record.task_family is None or record.split is None:
            continue
        previous = seen.setdefault(record.task_family, record.split)
        if previous != record.split:
            return Error(_split_error("task_family_split_leak"))
    return Ok(None)


def _check_digest_overlap(records: Iterable[SplitRecord]) -> EvalResult[None]:
    seen: dict[tuple[RecordKind, str], TaskSplit] = {}
    for record in records:
        if record.split is None:
            continue
        previous = seen.setdefault((record.kind, record.digest), record.split)
        if previous != record.split:
            return Error(_contamination_error())
    return Ok(None)


def check_split_invariants(*, is_v2: bool, records: tuple[SplitRecord, ...]) -> EvalResult[None]:
    """Enforce v2 split presence, family isolation, and cross-split content disjointness."""
    if not is_v2:
        return Ok(None)
    return (
        _check_required(records)
        .bind(lambda _: _check_family_leaks(records))
        .bind(lambda _: _check_digest_overlap(records))
    )
