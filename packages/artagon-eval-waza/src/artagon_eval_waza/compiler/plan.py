"""Benchmark split hygiene: v2 labels required, holdout quarantined, model sentinels dropped."""

from __future__ import annotations

from typing import Final

from expression import NOTHING, Error, Ok, Option
from pydantic import Field

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.primitives import ModelId, NonNegInt, PositiveInt, TaskSplit
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_waza._errors import split_error, tamper_error
from artagon_eval_waza._fp import collect
from artagon_eval_waza.compiler.manifest import CompiledWazaSuite
from artagon_eval_waza.compiler.tasks import WazaTask

__all__ = ["WazaBenchmarkPlan", "plan_benchmark"]

_SPLIT_ORDER: Final[tuple[TaskSplit, ...]] = ("train", "val", "test")


class WazaBenchmarkPlan(FrozenModel):
    """Executable train/val (or opted-in unsplit v1) tasks; holdout tasks are unrepresentable."""

    suite: CompiledWazaSuite
    executable_tasks: tuple[WazaTask, ...] = Field(min_length=1)
    splits_executed: tuple[TaskSplit, ...] = ()
    unsplit_task_count: NonNegInt = 0
    model: NullableOption[ModelId] = NOTHING

    @property
    def planned_sessions(self) -> PositiveInt:
        return len(self.executable_tasks) * self.suite.config.trials_per_task


def _admit(task: WazaTask, *, allow_unsplit_v1: bool) -> EvalResult[WazaTask]:
    match task.split.default_value(None):
        case None if not allow_unsplit_v1:
            return Error(split_error("invalid_task_split"))
        case "test":
            return Error(tamper_error("holdout_split_contaminated"))
        case _:
            return Ok(task)


def plan_benchmark(
    suite: CompiledWazaSuite,
    *,
    allow_unsplit_v1: bool,
    request_model: Option[ModelId],
) -> EvalResult[WazaBenchmarkPlan]:
    """Admit tasks by split; an explicit request model overrides the suite default model."""

    def build(tasks: tuple[WazaTask, ...]) -> WazaBenchmarkPlan:
        seen: frozenset[TaskSplit] = frozenset(
            split for task in tasks if (split := task.split.default_value(None)) is not None
        )
        return WazaBenchmarkPlan(
            suite=suite,
            executable_tasks=tasks,
            splits_executed=tuple(split for split in _SPLIT_ORDER if split in seen),
            unsplit_task_count=sum(1 for task in tasks if task.split.is_none()),
            model=request_model.or_else(suite.config.model),
        )

    admitted = collect(suite.tasks, lambda task: _admit(task, allow_unsplit_v1=allow_unsplit_v1))
    return admitted.map(build)
