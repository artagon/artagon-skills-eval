"""Lazy adapters from the packaged canonical rubrics to generator render models."""

from __future__ import annotations

from functools import lru_cache

from expression import Error, Ok

from artagon_eval_skills.contracts.inventory import (
    load_packaged_execution_rubric,
    load_packaged_rubric,
)

from .models import Rubric


class RubricLoadError(ValueError):
    """The packaged canonical rubric could not be loaded or validated."""


@lru_cache(maxsize=1)
def plan_rubric() -> Rubric:
    match load_packaged_rubric():
        case Ok(spec):
            return Rubric(
                version=spec.version,
                tier="plan",
                rules=tuple(spec.rules),
                note=spec.plan_note,
            )
        case Error(_):
            raise RubricLoadError


@lru_cache(maxsize=1)
def execution_rubric() -> Rubric:
    match load_packaged_execution_rubric():
        case Ok(spec):
            return Rubric(
                version=spec.version,
                tier="execution",
                rules=tuple(spec.rules),
                note=spec.execution_note,
            )
        case Error(_):
            raise RubricLoadError
