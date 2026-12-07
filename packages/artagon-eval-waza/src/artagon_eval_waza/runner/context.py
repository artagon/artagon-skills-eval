"""Shared runner context: core launch budget, abort latch, and subscription child env."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from expression import Error
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import NonNegInt, RedactedJsonValue
from artagon_eval_core.plugins.contracts import (
    AdapterRuntimeDeps,
    BenchmarkReceipt,
    BenchmarkRequest,
    WazaBenchmarkParams,
)
from artagon_eval_core.runtime.child_env import ChildEnvBuilder, ChildEnvSpec
from artagon_eval_core.runtime.latch import CampaignAbortLatch, LaunchBudget
from artagon_eval_waza.compiler.plan import WazaBenchmarkPlan
from artagon_eval_waza.pin import WazaPin

__all__ = [
    "WazaRunContext",
    "admit_launches",
    "base_metrics",
    "make_receipt",
    "subscription_env",
]


@dataclass(frozen=True, slots=True)
class WazaRunContext:
    """Per-benchmark effect bundle; latch and budget come from `artagon_eval_core.runtime`."""

    deps: AdapterRuntimeDeps
    request: BenchmarkRequest
    params: WazaBenchmarkParams
    run_dir: Path
    repo_root: Path
    ambient_env: HashTrieMap[str, str]
    platform_key: str
    pin_loader: Callable[[], EvalResult[WazaPin]]
    latch: CampaignAbortLatch
    budget: LaunchBudget


def subscription_env(ctx: WazaRunContext) -> EvalResult[HashTrieMap[str, str]]:
    """Allowlisted child env; any metered billing variable trips the latch (exit 4)."""
    built = ChildEnvBuilder().build_subscription_env(ChildEnvSpec(ambient=ctx.ambient_env))
    if isinstance(built, Error):
        ctx.latch.trip(built.error)
    return built


def admit_launches(ctx: WazaRunContext, count: int) -> EvalResult[NonNegInt]:
    """Check the latch, then consume `count` launches all-or-nothing; exhaustion trips it."""
    checked = ctx.latch.check()
    if isinstance(checked, Error):
        return Error(checked.error)
    consumed = ctx.budget.consume(count)
    if isinstance(consumed, Error):
        ctx.latch.trip(consumed.error)
    return consumed


def base_metrics(plan: WazaBenchmarkPlan) -> dict[str, RedactedJsonValue]:
    suite = plan.suite
    return {
        "tasks_compiled": len(suite.tasks),
        "tasks_executable": len(plan.executable_tasks),
        "graders_compiled": suite.grader_count,
        "unsplit_tasks": plan.unsplit_task_count,
        "trials_per_task": suite.config.trials_per_task,
        "planned_sessions": plan.planned_sessions,
        "suite_code_graders": suite.executes_suite_code,
    }


def make_receipt(
    plan: WazaBenchmarkPlan,
    *,
    plumbing_only: bool,
    cli_launches_used: NonNegInt,
    extra: Mapping[str, RedactedJsonValue],
) -> BenchmarkReceipt:
    metrics: dict[str, RedactedJsonValue] = base_metrics(plan) | dict(extra)
    return BenchmarkReceipt(
        adapter_name="waza",
        plumbing_only=plumbing_only,
        cli_launches_used=cli_launches_used,
        splits_executed=plan.splits_executed,
        summary_metrics=HashTrieMap(metrics),
    )
