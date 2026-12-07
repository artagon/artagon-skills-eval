"""Import Waza outcome v1.0 JSON and normalize it into canonical trial trace summaries."""

from __future__ import annotations

import hashlib
from typing import Literal

from expression import NOTHING, Error, Ok, Some
from pydantic import Field

from artagon_eval_core.domain.errors import EvalResult, SplitDataError, parse_model
from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.primitives import (
    ArmId,
    CampaignId,
    HarnessName,
    NonEmptyStr,
    NonNegFloat,
    NonNegInt,
    PositiveInt,
    TaskId,
    TaskSplit,
    TrialId,
    UnitFloat,
    parse_task_split,
    static_redacted_literal,
)
from artagon_eval_core.domain.types import FrozenModel, JsonValue
from artagon_eval_core.ports.effects import SecretScrubberPort, TrialTraceSummary
from artagon_eval_waza._errors import schema_error
from artagon_eval_waza._fp import collect
from artagon_eval_waza._jsonio import (
    JsonObject,
    decode_json_object,
    opt_list,
    opt_object,
    require_object,
)
from artagon_eval_waza.compiler.tasks import sanitize_task_id

__all__ = [
    "WazaOutcomeRun",
    "WazaOutcomeSummary",
    "WazaOutcomeTask",
    "ingest_waza_outcome",
    "outcome_to_traces",
]

WazaOutcomeStatus = Literal["passed", "failed", "error", "skipped"]


def _invalid_split() -> SplitDataError:
    return SplitDataError(
        reason_code="invalid_waza_split",
        message=static_redacted_literal("Waza outcome contains an invalid split"),
    )


def _trial_id(task_id: str, run_number: int) -> TrialId:
    suffix = f"-r{run_number:02d}"
    candidate = f"{task_id}{suffix}"
    if len(candidate) > 128:
        digest = hashlib.sha256(task_id.encode("utf-8")).hexdigest()[:12]
        prefix = task_id[: 128 - len(suffix) - len(digest) - 1]
        candidate = f"{prefix}-{digest}{suffix}"
    return TrialId(sanitize_task_id(candidate))


class WazaOutcomeRun(FrozenModel):
    run_number: PositiveInt
    status: WazaOutcomeStatus
    duration_ms: NonNegFloat = 0.0
    final_output: str = ""


class WazaOutcomeTask(FrozenModel):
    test_id: NonEmptyStr
    display_name: NonEmptyStr
    status: WazaOutcomeStatus
    split: NullableOption[TaskSplit] = NOTHING
    runs: tuple[WazaOutcomeRun, ...] = ()


class WazaOutcomeSummary(FrozenModel):
    schema_version: Literal["1.0"]
    eval_id: NonEmptyStr
    skill: NonEmptyStr
    eval_name: NonEmptyStr
    total_tests: NonNegInt
    succeeded: NonNegInt
    failed: NonNegInt
    errors: NonNegInt
    skipped: NonNegInt = 0
    pass_rate: UnitFloat
    tasks: tuple[WazaOutcomeTask, ...] = Field(default=())


def _num(value: JsonValue) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _run_payload(raw: JsonValue) -> EvalResult[object]:
    def build(body: JsonObject) -> object:
        return {
            "run_number": body.get("run_number"),
            "status": body.get("status"),
            "duration_ms": _num(body.get("duration_ms", 0)),
            "final_output": "" if body.get("final_output") is None else body.get("final_output"),
        }

    return require_object(raw, "invalid_waza_outcome").map(build)


def _task_payload(raw: JsonValue) -> EvalResult[object]:
    def build(body: JsonObject, runs: tuple[object, ...], split: TaskSplit | None) -> object:
        test_id = body.get("test_id")
        display_name = body.get("display_name")
        payload: dict[str, object] = {
            "test_id": test_id,
            "display_name": test_id if display_name is None else display_name,
            "status": body.get("status"),
            "split": split,
            "runs": runs,
        }
        return payload

    def with_body(body: JsonObject) -> EvalResult[object]:
        def with_runs(runs: tuple[object, ...]) -> EvalResult[object]:
            raw_split = body.get("split")
            if raw_split is None:
                return Ok(build(body, runs, None))
            return (
                parse_task_split(raw_split)
                .map(lambda split: build(body, runs, split))
                .map_error(lambda _err: _invalid_split())
            )

        return (
            opt_list(body, "runs")
            .bind(lambda raw_runs: collect(raw_runs, _run_payload))
            .bind(with_runs)
        )

    return require_object(raw, "invalid_waza_outcome").bind(with_body)


def _summary_payload(body: JsonObject, tasks: tuple[object, ...]) -> EvalResult[object]:
    def build(stats: JsonObject) -> object:
        return {
            "schema_version": body.get("schemaVersion"),
            "eval_id": body.get("eval_id"),
            "skill": body.get("skill"),
            "eval_name": body.get("eval_name"),
            "total_tests": stats.get("total_tests"),
            "succeeded": stats.get("succeeded"),
            "failed": stats.get("failed"),
            "errors": stats.get("errors"),
            "skipped": stats.get("skipped", 0),
            "pass_rate": _num(stats.get("pass_rate")),
            "tasks": tasks,
        }

    return opt_object(body, "summary").map(build)


def ingest_waza_outcome(text: str) -> EvalResult[WazaOutcomeSummary]:
    """Parse Waza outcome JSON; require `schemaVersion == "1.0"` and a `tasks` array."""

    def with_body(body: JsonObject) -> EvalResult[WazaOutcomeSummary]:
        raw_tasks = body.get("tasks")
        if body.get("schemaVersion") != "1.0" or not isinstance(raw_tasks, tuple):
            return Error(schema_error("invalid_waza_outcome"))
        return (
            collect(raw_tasks, _task_payload)
            .bind(lambda tasks: _summary_payload(body, tasks))
            .bind(lambda payload: parse_model(WazaOutcomeSummary, payload))
            .map_error(lambda _err: schema_error("invalid_waza_outcome"))
        )

    return decode_json_object(text, "invalid_waza_outcome").bind(with_body)


def outcome_to_traces(
    summary: WazaOutcomeSummary,
    *,
    campaign_id: CampaignId,
    arm_id: ArmId,
    harness: HarnessName,
    scrubber: SecretScrubberPort,
) -> tuple[TrialTraceSummary, ...]:
    """Map every non-skipped run onto a redacted `TrialTraceSummary` (passed -> completed)."""
    traces: list[TrialTraceSummary] = []
    for task in summary.tasks:
        task_id = sanitize_task_id(task.test_id)
        for run in task.runs:
            if run.status == "skipped":
                continue
            output = run.final_output
            traces.append(
                TrialTraceSummary(
                    trial_id=_trial_id(task_id, run.run_number),
                    campaign_id=campaign_id,
                    arm_id=arm_id,
                    task_id=TaskId(task_id),
                    harness=harness,
                    status="completed" if run.status == "passed" else "failed",
                    final_output_text=Some(scrubber.scrub(output)) if output else NOTHING,
                    duration_ms=run.duration_ms,
                )
            )
    return tuple(traces)
