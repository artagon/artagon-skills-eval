"""Run a confined lane plan using bounded subscription-only effects."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from time import monotonic

from expression import Error, Ok, Some
from rpds import HashTrieMap

from artagon_eval_core.domain.billing import (
    enforce_subscription_no_metered_env,
    is_forbidden_subscription_arg,
)
from artagon_eval_core.domain.errors import EvalResult, MultiplexerError
from artagon_eval_core.domain.primitives import (
    RedactedStr,
    SafeId,
    UnitFloat,
    static_redacted_literal,
)
from artagon_eval_core.domain.schedule import detect_quota_censoring
from artagon_eval_core.domain.types import FrozenModel, PersistentMap
from artagon_eval_core.ports.effects import (
    FilesystemPort,
    SecretScrubberPort,
    SubprocessPort,
    SubprocessRequest,
    SubprocessResult,
)
from artagon_eval_core.runtime.child_env import ChildEnvBuilder, ChildEnvSpec
from artagon_eval_core.runtime.latch import CampaignAbortLatch, LaunchBudget
from artagon_eval_skills.workflows.lanes_build import LanePlan
from artagon_eval_skills.workflows.support import (
    billing_refusal,
    confine_run,
    decode_model,
    invalid,
    read_model,
    write_model,
)


class LaneTrialOutput(FrozenModel):
    trial_id: str
    lane_id: SafeId
    task_id: SafeId
    score: UnitFloat
    stdout: str
    stderr: str


class RunnerScore(FrozenModel):
    score: UnitFloat


class LaneResults(FrozenModel):
    outputs: tuple[LaneTrialOutput, ...]


class LaneRunReceipt(FrozenModel):
    run_id: SafeId
    trials_completed: int


class LaneRunnerRequest(FrozenModel):
    argv: tuple[str, ...]
    run_dir: Path


def subscription_child_env(
    env: Mapping[str, str], argv: tuple[str, ...]
) -> EvalResult[PersistentMap[str, str]]:
    if not argv or not argv[0] or any("\0" in arg for arg in argv):
        return invalid("invalid_runner_argv", static_redacted_literal("Runner argv is invalid"))
    if any(is_forbidden_subscription_arg(arg) for arg in argv):
        return billing_refusal()
    return ChildEnvBuilder().build_subscription_env(ChildEnvSpec(ambient=HashTrieMap(env)))


def checked_output(
    result: SubprocessResult, scrubber: SecretScrubberPort
) -> EvalResult[tuple[RedactedStr, RedactedStr]]:
    quota = detect_quota_censoring(
        result.returncode,
        result.stdout,
        result.stderr,
        allow_zero_exit_explicit_error=True,
    ).as_eval_result()
    if isinstance(quota, Error):
        return Error(quota.error)
    if result.returncode or result.timed_out:
        return Error(
            MultiplexerError(
                reason_code="skill_runner_failed",
                message=scrubber.scrub_excerpt(
                    stdout_text=result.stdout, stderr_text=result.stderr
                ),
            )
        )
    return Ok((scrubber.scrub(result.stdout), scrubber.scrub(result.stderr)))


def _requests(
    plan: LanePlan, runner: LaneRunnerRequest, child_env: PersistentMap[str, str]
) -> tuple[SubprocessRequest, ...]:
    arms = {arm.lane_id: arm for arm in plan.arms}
    cases = {str(case.task_id): case for case in (*plan.suite.train_cases, *plan.suite.val_cases)}
    return tuple(
        SubprocessRequest(
            argv=(
                *runner.argv,
                "--lane",
                slot.arm_id,
                "--task",
                slot.task_id,
                "--harness",
                slot.harness,
                f"--model={arms[slot.arm_id].model}",
                "--run-dir",
                str(runner.run_dir),
                *(
                    ("--effort", arms[slot.arm_id].effort.default_value(""))
                    if arms[slot.arm_id].effort.is_some()
                    else ()
                ),
            ),
            cwd=runner.run_dir,
            env=child_env,
            timeout_seconds=float(plan.max_wall_seconds),
            stdin_text=Some(cases[slot.task_id].prompt),
        )
        for slot in plan.schedule.slots()
    )


def _launch(
    runner: SubprocessPort,
    scrubber: SecretScrubberPort,
    request: SubprocessRequest,
    latch: CampaignAbortLatch,
    deadline: float,
) -> EvalResult[tuple[RunnerScore, RedactedStr, RedactedStr]]:
    remaining = deadline - monotonic()
    if remaining <= 0.0:
        return Error(
            MultiplexerError(
                reason_code="skill_runner_deadline_exceeded",
                message=static_redacted_literal("Skill evaluation ran out of wall time"),
            )
        )
    limited = SubprocessRequest(
        argv=request.argv,
        cwd=request.cwd,
        env=request.env,
        stdin_text=request.stdin_text,
        timeout_seconds=remaining,
    )
    return (
        latch.check()
        .bind(lambda _: runner.run(limited))
        .bind(lambda response: _score_response(response, scrubber))
    )


def _score_response(
    response: SubprocessResult, scrubber: SecretScrubberPort
) -> EvalResult[tuple[RunnerScore, RedactedStr, RedactedStr]]:
    streams = checked_output(response, scrubber)
    if isinstance(streams, Error):
        return Error(streams.error)
    stdout, stderr = streams.ok
    return decode_model(RunnerScore, response.stdout).map(lambda score: (score, stdout, stderr))


def _run(
    plan: LanePlan,
    *,
    command: LaneRunnerRequest,
    child_env: PersistentMap[str, str],
    runner: SubprocessPort,
    scrubber: SecretScrubberPort,
    latch: CampaignAbortLatch,
    budget: LaunchBudget,
) -> EvalResult[tuple[LaneTrialOutput, ...]]:
    slots = plan.schedule.slots()
    if any(slot.auth_mode != "subscription" for slot in slots):
        return billing_refusal()
    if len(slots) > plan.max_calls.default_value(len(slots)):
        return billing_refusal()
    admitted = latch.check().bind(lambda _: budget.consume(len(slots)))
    if isinstance(admitted, Error):
        return Error(admitted.error)
    latch.register_termination_hook(runner.terminate_active_groups)
    outputs: list[LaneTrialOutput] = []
    deadline = monotonic() + plan.max_wall_seconds
    for slot, request in zip(slots, _requests(plan, command, child_env), strict=True):
        result = _launch(runner, scrubber, request, latch, deadline)
        if isinstance(result, Error):
            latch.trip(result.error)
            return Error(result.error)
        score, stdout, stderr = result.ok
        outputs.append(
            LaneTrialOutput(
                trial_id=slot.trial_id,
                lane_id=slot.arm_id,
                task_id=slot.task_id,
                score=score.score,
                stdout=stdout,
                stderr=stderr,
            )
        )
    return Ok(tuple(outputs))


def lanes_run(
    fs: FilesystemPort,
    repo_root: Path,
    run_dir: Path,
    argv: tuple[str, ...],
    *,
    env: Mapping[str, str],
    runner: SubprocessPort,
    scrubber: SecretScrubberPort,
    latch: CampaignAbortLatch,
    budget: LaunchBudget,
) -> EvalResult[LaneRunReceipt]:
    checked = enforce_subscription_no_metered_env(env).bind(
        lambda _: subscription_child_env(env, argv)
    )
    if isinstance(checked, Error):
        return Error(checked.error)
    confined = confine_run(fs, repo_root, run_dir)
    if isinstance(confined, Error):
        return Error(confined.error)
    run = confined.ok
    return (
        read_model(fs, run.path / "lane-plan.json", LanePlan)
        .bind(
            lambda plan: fs.create_private_dir_0700(run.path).bind(
                lambda _: _run(
                    plan,
                    command=LaneRunnerRequest(argv=argv, run_dir=run.path),
                    child_env=checked.ok,
                    runner=runner,
                    scrubber=scrubber,
                    latch=latch,
                    budget=budget,
                )
            )
        )
        .bind(
            lambda rows: write_model(
                fs, run.path / "lane-results.json", LaneResults(outputs=rows)
            ).map(lambda _: LaneRunReceipt(run_id=run.run_id, trials_completed=len(rows)))
        )
    )
