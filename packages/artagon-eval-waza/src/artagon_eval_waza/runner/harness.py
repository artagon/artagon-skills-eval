"""harness-eval mode: compile a multi-harness subscription protocol under a launch budget."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from expression import Error
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import HarnessName, RedactedJsonValue
from artagon_eval_core.domain.types import JsonValue
from artagon_eval_core.plugins.contracts import BenchmarkReceipt
from artagon_eval_core.runtime.jcs import jcs_bytes
from artagon_eval_waza._errors import schema_error
from artagon_eval_waza._jsonio import JsonObject
from artagon_eval_waza.compiler.plan import WazaBenchmarkPlan
from artagon_eval_waza.runner.context import (
    WazaRunContext,
    admit_launches,
    make_receipt,
    subscription_env,
)

__all__ = ["HARNESS_PROTOCOL_NAME", "build_harness_protocol", "run_harness_eval"]

HARNESS_PROTOCOL_NAME: Final[str] = "waza-harness-eval.protocol.json"


def _obj(pairs: Mapping[str, JsonValue]) -> JsonObject:
    return HashTrieMap(pairs)


def _arm(ctx: WazaRunContext, plan: WazaBenchmarkPlan, harness: HarnessName) -> JsonObject:
    return _obj(
        {
            "arm_id": f"{harness}-sub",
            "harness": harness,
            "auth_mode": "subscription",
            "model": plan.model.default_value(None),
            "effort": ctx.request.effort.default_value(None),
        }
    )


def build_harness_protocol(
    ctx: WazaRunContext, plan: WazaBenchmarkPlan, harnesses: tuple[HarnessName, ...]
) -> JsonObject:
    """Protocol references task files by path and digest; raw prompts are never copied."""
    suite = plan.suite
    tasks = tuple(
        _obj(
            {
                "task_id": task.task_id,
                "split": task.split.default_value(None),
                "source_rel": task.source_rel,
                "content_sha256": task.content_sha256,
            }
        )
        for task in plan.executable_tasks
    )
    budget = _obj(
        {
            "max_wall_seconds": suite.config.timeout_seconds,
            "max_cli_launches": ctx.params.max_cli_launches,
        }
    )
    return _obj(
        {
            "schema_version": "harness-eval-protocol/v1",
            "surface": ctx.request.surface,
            "campaign_id": ctx.request.campaign_id,
            "skill": suite.skill.default_value(suite.name),
            "repetitions": suite.config.trials_per_task,
            "budget": budget,
            "arms": tuple(_arm(ctx, plan, harness) for harness in harnesses),
            "tasks": tasks,
            "source": _obj(
                {"eval_yaml_rel": suite.eval_yaml_rel, "eval_sha256": suite.eval_sha256}
            ),
        }
    )


def _write_protocol(ctx: WazaRunContext, protocol: JsonObject) -> EvalResult[None]:
    fs = ctx.deps.fs
    return jcs_bytes(protocol).bind(
        lambda payload: fs.resolve_contained(ctx.run_dir, HARNESS_PROTOCOL_NAME).bind(
            lambda path: fs.atomic_write_0600(path, payload + b"\n")
        )
    )


def run_harness_eval(ctx: WazaRunContext, plan: WazaBenchmarkPlan) -> EvalResult[BenchmarkReceipt]:
    """Refuse billing env, reserve every planned launch up front, then emit the protocol."""
    harnesses: tuple[HarnessName, ...] = tuple(dict.fromkeys(ctx.params.harnesses))
    if not harnesses:
        return Error(schema_error("empty_waza_harnesses"))
    planned = len(harnesses) * plan.planned_sessions
    extra: dict[str, RedactedJsonValue] = {
        "harness_count": len(harnesses),
        "planned_cli_launches": planned,
    }
    return (
        subscription_env(ctx)
        .bind(lambda _env: admit_launches(ctx, planned))
        .bind(lambda _left: _write_protocol(ctx, build_harness_protocol(ctx, plan, harnesses)))
        .map(lambda _none: make_receipt(plan, plumbing_only=True, cli_launches_used=0, extra=extra))
    )
