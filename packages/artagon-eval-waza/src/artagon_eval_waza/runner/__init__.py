"""Waza benchmark runners: mock, copilot-sdk, and harness-eval modes plus mode dispatch."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import assert_never

from expression import Error, Ok
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.plugins.contracts import (
    AdapterRuntimeDeps,
    BenchmarkReceipt,
    BenchmarkRequest,
    WazaBenchmarkParams,
)
from artagon_eval_core.runtime.latch import CampaignAbortLatch, LaunchBudget
from artagon_eval_waza._errors import tamper_error
from artagon_eval_waza.compiler.manifest import compile_waza_suite
from artagon_eval_waza.compiler.plan import WazaBenchmarkPlan, plan_benchmark
from artagon_eval_waza.pin import WazaPin, load_waza_pin
from artagon_eval_waza.runner.context import WazaRunContext
from artagon_eval_waza.runner.copilot_sdk import run_copilot_sdk
from artagon_eval_waza.runner.harness import run_harness_eval
from artagon_eval_waza.runner.mock import run_mock

__all__ = ["WazaRunContext", "dispatch_mode", "run_waza_benchmark"]


def dispatch_mode(ctx: WazaRunContext, plan: WazaBenchmarkPlan) -> EvalResult[BenchmarkReceipt]:
    mode = ctx.params.waza_mode
    match mode:
        case "mock":
            return Ok(run_mock(plan))
        case "copilot-sdk":
            return run_copilot_sdk(ctx, plan)
        case "harness-eval":
            return run_harness_eval(ctx, plan)
        case _:
            assert_never(mode)


def _repo_root(run_dir: Path) -> EvalResult[Path]:
    # ConfinedScratchPath proves run_dir == <repo>/scratch/skill-eval/<campaign>.
    parents = run_dir.parents
    if len(parents) < 3 or not run_dir.is_absolute():
        return Error(tamper_error("unconfined_run_dir"))
    return Ok(parents[2])


def run_waza_benchmark(
    request: BenchmarkRequest,
    params: WazaBenchmarkParams,
    deps: AdapterRuntimeDeps,
    *,
    ambient_env: HashTrieMap[str, str],
    platform_key: str,
    pin_loader: Callable[[], EvalResult[WazaPin]] = load_waza_pin,
) -> EvalResult[BenchmarkReceipt]:
    """Compile -> split plan -> mode runner. Mock mode admits legacy unsplit v1 tasks."""
    run_dir = request.run_dir.path
    allow_unsplit = params.allow_unsplit_v1 or params.waza_mode == "mock"

    def with_root(repo_root: Path) -> EvalResult[BenchmarkReceipt]:
        ctx = WazaRunContext(
            deps=deps,
            request=request,
            params=params,
            run_dir=run_dir,
            repo_root=repo_root,
            ambient_env=ambient_env,
            platform_key=platform_key,
            pin_loader=pin_loader,
            latch=CampaignAbortLatch(),
            budget=LaunchBudget(params.max_cli_launches),
        )
        return (
            compile_waza_suite(
                deps.fs, repo_root, params.eval_yaml_rel, trust_suite_code=params.trust_suite_code
            )
            .bind(
                lambda suite: plan_benchmark(
                    suite, allow_unsplit_v1=allow_unsplit, request_model=request.model
                )
            )
            .bind(lambda plan: dispatch_mode(ctx, plan))
        )

    return _repo_root(run_dir).bind(with_root)
