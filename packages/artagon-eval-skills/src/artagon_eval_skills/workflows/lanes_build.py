"""Build reproducible subscription-only plans from train and validation cases."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Self

from expression import NOTHING, Error, Ok
from pydantic import model_validator

from artagon_eval_core.domain.errors import EvalResult, parse_model
from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.primitives import (
    EffortLevel,
    ModelId,
    PositiveInt,
    SafeId,
    WallSeconds,
    static_redacted_literal,
)
from artagon_eval_core.domain.protocol import DraftProtocol, ResolvedProtocol
from artagon_eval_core.domain.schedule import CampaignSchedule, ScheduleSlot, build_abba_schedule
from artagon_eval_core.domain.splits import (
    EvalCase,
    ProtocolTaskSpec,
    QuarantinedSuiteSplit,
    TestEvalCase,
    TrainEvalCase,
    ValEvalCase,
    partition_cases,
    quarantine_split,
)
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_core.ports.effects import FilesystemPort
from artagon_eval_skills.contracts._invariants import normalize_prompt_text
from artagon_eval_skills.workflows.support import (
    confine_run,
    content_digest,
    guard_protocol,
    invalid,
    write_model,
)


class LaneArm(FrozenModel):
    lane_id: SafeId
    model: ModelId
    effort: NullableOption[EffortLevel]


class LanePlan(FrozenModel):
    schedule: CampaignSchedule
    arms: tuple[LaneArm, ...]
    suite: QuarantinedSuiteSplit
    max_wall_seconds: WallSeconds
    max_calls: NullableOption[PositiveInt] = NOTHING

    @model_validator(mode="after")
    def _validate_references(self) -> Self:
        slots = self.schedule.slots()
        lane_ids = _unique_ids(tuple(arm.lane_id for arm in self.arms))
        case_ids = _unique_ids(
            tuple(case.task_id for case in (*self.suite.train_cases, *self.suite.val_cases))
        )
        if not slots or not _known_slots(slots, lane_ids, case_ids):
            msg = "Schedule references unknown lanes or cases"
            raise ValueError(msg)
        _ = _unique_ids(tuple(s.trial_id for s in slots))
        return self


def _unique_ids(ids: tuple[str, ...]) -> frozenset[str]:
    unique = frozenset(ids)
    if len(unique) != len(ids):
        msg = "Duplicate lane, task, or trial identifier"
        raise ValueError(msg)
    return unique


def _known_slots(
    slots: tuple[ScheduleSlot, ...], lane_ids: frozenset[str], case_ids: frozenset[str]
) -> bool:
    return all(slot.arm_id in lane_ids and slot.task_id in case_ids for slot in slots)


class LanePlanReceipt(FrozenModel):
    run_id: SafeId
    trials: int
    test_quarantined_count: int


def _case(task: ProtocolTaskSpec) -> EvalResult[EvalCase]:
    digest = content_digest(normalize_prompt_text(task.prompt))
    match task.split.default_value(None):
        case "train":
            return Ok(
                TrainEvalCase(task_id=task.task_id, prompt=task.prompt, content_sha256=digest)
            )
        case "val":
            return Ok(ValEvalCase(task_id=task.task_id, prompt=task.prompt, content_sha256=digest))
        case "test":
            return Ok(TestEvalCase(task_id=task.task_id, prompt=task.prompt, content_sha256=digest))
        case _:
            return invalid(
                "missing_task_split", static_redacted_literal("Every task needs a split")
            )


def quarantine_tasks(tasks: tuple[ProtocolTaskSpec, ...]) -> EvalResult[QuarantinedSuiteSplit]:
    cases: list[EvalCase] = []
    for task in tasks:
        parsed = _case(task)
        if isinstance(parsed, Error):
            return Error(parsed.error)
        cases.append(parsed.ok)
    return partition_cases(tuple(cases)).bind(quarantine_split)


def _plan(protocol: ResolvedProtocol, suite: QuarantinedSuiteSplit) -> EvalResult[LanePlan]:
    arms = tuple(
        LaneArm(lane_id=arm.spec.arm_id, model=arm.model, effort=arm.effort)
        for arm in protocol.arms
    )
    return build_abba_schedule(protocol).map(
        lambda schedule: LanePlan(
            schedule=schedule,
            arms=arms,
            suite=suite,
            max_wall_seconds=protocol.budget.max_wall_seconds,
            max_calls=protocol.budget.max_calls,
        )
    )


def _schedule(
    draft: DraftProtocol, suite: QuarantinedSuiteSplit, *, allow_host_pin: bool
) -> EvalResult[LanePlan]:
    tasks = tuple(task for task in draft.tasks if task.split.default_value(None) != "test")
    filtered = parse_model(
        DraftProtocol, dict(draft.core_items(), arms=draft.arms, surface="skill_eval", tasks=tasks)
    )
    return filtered.bind(lambda d: d.resolve(allow_host_pin=allow_host_pin)).bind(
        lambda p: _plan(p, suite)
    )


def build_lane_plan(
    draft: DraftProtocol, *, env: Mapping[str, str], allow_host_pin: bool = False
) -> EvalResult[LanePlan]:
    return guard_protocol(env, draft).bind(
        lambda _: quarantine_tasks(draft.tasks).bind(
            lambda suite: _schedule(draft, suite, allow_host_pin=allow_host_pin)
        )
    )


def _persist(
    fs: FilesystemPort, repo_root: Path, run_dir: Path, plan: LanePlan
) -> EvalResult[LanePlanReceipt]:
    return confine_run(fs, repo_root, run_dir, create=True).bind(
        lambda run: write_model(fs, run.path / "lane-plan.json", plan).map(
            lambda _: LanePlanReceipt(
                run_id=run.run_id,
                trials=len(plan.schedule.slots()),
                test_quarantined_count=plan.suite.test_quarantined_count,
            )
        )
    )


def lanes_build(
    fs: FilesystemPort,
    repo_root: Path,
    run_dir: Path,
    draft: DraftProtocol,
    *,
    env: Mapping[str, str],
    allow_host_pin: bool = False,
) -> EvalResult[LanePlanReceipt]:
    return build_lane_plan(draft, env=env, allow_host_pin=allow_host_pin).bind(
        lambda plan: _persist(fs, repo_root, run_dir, plan)
    )
