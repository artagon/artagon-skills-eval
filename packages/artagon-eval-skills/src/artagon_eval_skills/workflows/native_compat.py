"""Normalize legacy case and result fields without modifying their sources."""

from __future__ import annotations

from expression import NOTHING, Ok, Option, Some

from artagon_eval_core.domain.errors import EvalResult, parse_model
from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.primitives import (
    MODEL_SENTINELS,
    ModelId,
    SafeId,
    TaskSplit,
    UnitFloat,
    static_redacted_literal,
)
from artagon_eval_core.domain.splits import (
    EvalCase,
    TestEvalCase,
    TrainEvalCase,
    ValEvalCase,
    normalize_task_split,
)
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_skills.workflows.support import content_digest, invalid


class NativeCase(FrozenModel):
    task_id: str
    prompt: str
    split: str


class NativeResult(FrozenModel):
    lane_id: SafeId
    task_id: SafeId
    split: str
    model: str | None = None
    score: UnitFloat


class NormalizedResult(FrozenModel):
    lane_id: SafeId
    task_id: SafeId
    split: TaskSplit
    model: NullableOption[ModelId]
    score: UnitFloat


def normalize_model(raw: object) -> EvalResult[Option[ModelId]]:
    if raw is None:
        return Ok(NOTHING)
    if not isinstance(raw, str):
        return invalid("invalid_native_model", static_redacted_literal("Invalid native model"))
    value = raw.strip()
    return Ok(NOTHING if value.lower() in MODEL_SENTINELS else Some(value))


def normalize_case(case: NativeCase) -> EvalResult[EvalCase]:
    raw = {
        "task_id": case.task_id,
        "prompt": case.prompt,
        "content_sha256": content_digest(case.prompt),
    }
    return normalize_task_split(case.split).bind(lambda split: _parse_case(raw, split))


def _parse_case(raw: dict[str, str], split: TaskSplit) -> EvalResult[EvalCase]:
    match split:
        case "train":
            return parse_model(TrainEvalCase, raw).map(lambda case: case)
        case "val":
            return parse_model(ValEvalCase, raw).map(lambda case: case)
        case "test":
            return parse_model(TestEvalCase, raw).map(lambda case: case)


def normalize_result(result: NativeResult) -> EvalResult[NormalizedResult]:
    return normalize_task_split(result.split).bind(
        lambda split: normalize_model(result.model).map(
            lambda model: NormalizedResult(
                lane_id=result.lane_id,
                task_id=result.task_id,
                split=split,
                model=model,
                score=result.score,
            )
        )
    )
