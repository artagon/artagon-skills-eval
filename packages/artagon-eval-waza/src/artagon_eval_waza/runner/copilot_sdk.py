"""copilot-sdk mode: run the pinned `waza` binary under a subscription-only child env."""

from __future__ import annotations

from pathlib import Path
from typing import Final

from expression import Error, Option, Some
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import ModelId, RedactedJsonValue
from artagon_eval_core.plugins.contracts import BenchmarkReceipt
from artagon_eval_core.ports.effects import SubprocessRequest, SubprocessResult
from artagon_eval_waza._errors import runner_error
from artagon_eval_waza.compiler.plan import WazaBenchmarkPlan
from artagon_eval_waza.exporter.ingest import WazaOutcomeSummary, ingest_waza_outcome
from artagon_eval_waza.pin import WazaBinaryReceipt, discard_staging, verify_waza_binary
from artagon_eval_waza.runner.context import (
    WazaRunContext,
    admit_launches,
    make_receipt,
    subscription_env,
)

__all__ = ["COPILOT_SDK_OUTCOME_NAME", "build_copilot_sdk_argv", "run_copilot_sdk"]

COPILOT_SDK_OUTCOME_NAME: Final[str] = "copilot-sdk.waza-outcome.json"
_MAX_OUTCOME_BYTES: Final[int] = 16_777_216


def build_copilot_sdk_argv(
    binary: Path, eval_yaml: Path, output: Path, model: Option[ModelId]
) -> tuple[str, ...]:
    """`waza run <eval.yaml> --output <file> [--model <id>]`; sentinel models never appear."""
    base = (str(binary), "run", str(eval_yaml), "--output", str(output))
    match model:
        case Some(model_id):
            return (*base, "--model", model_id)
        case _:
            return base


def _outcome_metrics(summary: WazaOutcomeSummary, returncode: int) -> dict[str, RedactedJsonValue]:
    return {
        "waza_returncode": returncode,
        "outcome_total_tests": summary.total_tests,
        "outcome_succeeded": summary.succeeded,
        "outcome_failed": summary.failed,
        "outcome_errors": summary.errors,
        "outcome_pass_rate": summary.pass_rate,
    }


def _finalize(
    ctx: WazaRunContext, plan: WazaBenchmarkPlan, result: SubprocessResult, output: Path
) -> EvalResult[BenchmarkReceipt]:
    if result.timed_out:
        return Error(runner_error("waza_timeout"))
    if result.returncode != 0:
        return Error(runner_error("waza_process_failed"))
    text = ctx.deps.fs.read_regular_utf8(output, max_bytes=_MAX_OUTCOME_BYTES)
    if isinstance(text, Error):
        reason = "waza_process_failed" if result.returncode != 0 else "waza_outcome_missing"
        return Error(runner_error(reason))
    return ingest_waza_outcome(text.ok).map(
        lambda summary: make_receipt(
            plan,
            plumbing_only=False,
            cli_launches_used=plan.planned_sessions,
            extra=_outcome_metrics(summary, result.returncode),
        )
    )


def _launch(
    ctx: WazaRunContext,
    plan: WazaBenchmarkPlan,
    env: HashTrieMap[str, str],
    binary: WazaBinaryReceipt,
) -> EvalResult[BenchmarkReceipt]:
    fs = ctx.deps.fs
    sessions = plan.planned_sessions
    timeout = float(plan.suite.config.timeout_seconds * sessions)

    def run(eval_yaml: Path, output: Path) -> EvalResult[BenchmarkReceipt]:
        try:
            output.unlink(missing_ok=True)
        except OSError:
            return Error(runner_error("waza_outcome_missing"))
        argv = build_copilot_sdk_argv(binary.binary, eval_yaml, output, plan.model)
        request = SubprocessRequest(argv=argv, cwd=ctx.run_dir, env=env, timeout_seconds=timeout)

        def finalize(result: SubprocessResult) -> EvalResult[BenchmarkReceipt]:
            return _finalize(ctx, plan, result, output)

        return admit_launches(ctx, sessions).bind(
            lambda _left: ctx.deps.subprocess.run(request).bind(finalize)
        )

    return fs.resolve_contained(ctx.repo_root, plan.suite.eval_yaml_rel).bind(
        lambda eval_yaml: fs.resolve_contained(ctx.run_dir, COPILOT_SDK_OUTCOME_NAME).bind(
            lambda output: run(eval_yaml, output)
        )
    )


def run_copilot_sdk(ctx: WazaRunContext, plan: WazaBenchmarkPlan) -> EvalResult[BenchmarkReceipt]:
    """Billing guard -> pin hash -> version probe -> budget admission -> bounded `waza run`."""

    def with_env(env: HashTrieMap[str, str]) -> EvalResult[BenchmarkReceipt]:
        def launch_and_cleanup(binary: WazaBinaryReceipt) -> EvalResult[BenchmarkReceipt]:
            outcome = _launch(ctx, plan, env, binary)
            if not discard_staging(binary.staging_dir):
                return Error(runner_error("waza_binary_cleanup_failed"))
            return outcome

        def register_then_verify(_none: None) -> EvalResult[BenchmarkReceipt]:
            ctx.latch.register_termination_hook(ctx.deps.subprocess.terminate_active_groups)
            return ctx.pin_loader().bind(
                lambda pin: verify_waza_binary(
                    ctx.deps.fs,
                    ctx.deps.subprocess,
                    pin,
                    path_env=env.get("PATH") or "",
                    platform_key=ctx.platform_key,
                ).bind(launch_and_cleanup)
            )

        return ctx.latch.check().bind(register_then_verify)

    return subscription_env(ctx).bind(with_env)
