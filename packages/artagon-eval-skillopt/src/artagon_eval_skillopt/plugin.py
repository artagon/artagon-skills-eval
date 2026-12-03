"""Pluggy entry point for isolated subscription SkillOpt."""

from __future__ import annotations

from dataclasses import dataclass

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.plugins.contracts import (
    AdapterRuntimeDeps,
    OptimizerReceipt,
    OptimizerRequest,
    opt_hookimpl,
)


@dataclass(frozen=True, slots=True)
class SkillOptOptimizerAdapter:
    name: str = "skillopt"
    install_extra: str = "skillopt"

    @opt_hookimpl
    def run_optimization(
        self,
        request: OptimizerRequest,
        deps: AdapterRuntimeDeps,
    ) -> EvalResult[OptimizerReceipt]:
        from artagon_eval_skillopt.optimizer import optimize

        return optimize(request, deps)

    def run_sleep(self, tokens: tuple[str, ...]) -> EvalResult[None]:
        """Dispatch the proxy's dry-run arguments to the isolated launcher."""
        from artagon_eval_skillopt.cli import run_sleep

        return run_sleep(("dry-run", *tokens))


def create_optimizer_adapter() -> SkillOptOptimizerAdapter:
    return SkillOptOptimizerAdapter()
