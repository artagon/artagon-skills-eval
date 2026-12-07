"""Mock mode: deterministic plumbing-only receipt with zero CLI launches or provider calls."""

from __future__ import annotations

from artagon_eval_core.plugins.contracts import BenchmarkReceipt
from artagon_eval_waza.compiler.plan import WazaBenchmarkPlan
from artagon_eval_waza.runner.context import make_receipt

__all__ = ["run_mock"]


def run_mock(plan: WazaBenchmarkPlan) -> BenchmarkReceipt:
    """Compile-and-route smoke result; never spawns a process or touches the budget."""
    return make_receipt(plan, plumbing_only=True, cli_launches_used=0, extra={})
