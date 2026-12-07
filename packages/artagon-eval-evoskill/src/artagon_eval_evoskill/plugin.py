"""Lazy EvoSkill subscription optimizer entry point."""

from __future__ import annotations

import os
from dataclasses import dataclass

from expression import Error
from rpds import HashTrieMap

from artagon_eval_core.domain.billing import enforce_subscription_no_metered_env
from artagon_eval_core.domain.errors import EvalResult, SchemaUsageError
from artagon_eval_core.domain.primitives import static_redacted_literal
from artagon_eval_core.plugins.contracts import (
    AdapterRuntimeDeps,
    OptimizerReceipt,
    OptimizerRequest,
    opt_hookimpl,
)


@dataclass(frozen=True, slots=True)
class EvoSkillOptimizerAdapter:
    name: str = "evoskill"
    install_extra: str = "evoskill"

    @opt_hookimpl
    def run_optimization(
        self,
        request: OptimizerRequest,
        deps: AdapterRuntimeDeps,
    ) -> EvalResult[OptimizerReceipt]:
        if request.adapter_name != "evoskill":
            return Error(
                SchemaUsageError(
                    reason_code="optimizer_name_mismatch",
                    message=static_redacted_literal("Expected an EvoSkill optimizer request"),
                )
            )
        from artagon_eval_core.runtime.latch import CampaignAbortLatch, LaunchBudget
        from artagon_eval_core.shell.catalog_loader import load_capability
        from artagon_eval_evoskill._common import tamper
        from artagon_eval_evoskill.artifacts import load_seed, publish
        from artagon_eval_evoskill.evolver import Evolution, prepare_cases, validate_seed
        from artagon_eval_evoskill.loader import scoped_evoskill_loader
        from artagon_eval_evoskill.solver import CliSolver

        confined = deps.fs.confine_scratch_dir(
            request.run_dir.path.parents[2], request.run_dir.path, create=True
        )
        if isinstance(confined, Error):
            return Error(confined.error)

        ambient = HashTrieMap(dict(os.environ))
        checked = enforce_subscription_no_metered_env(ambient)
        if isinstance(checked, Error):
            return Error(checked.error)
        if not request.os_sandbox_active and not request.allow_unsandboxed_candidates:
            return Error(tamper("sandbox_required"))
        with scoped_evoskill_loader() as loaded:
            cases = loaded.bind(lambda api: prepare_cases(api, request))
        if isinstance(cases, Error):
            return Error(cases.error)
        capability = load_capability(request.harness)
        if isinstance(capability, Error):
            return Error(capability.error)
        budget, latch = LaunchBudget(request.max_cli_launches), CampaignAbortLatch()
        latch.register_termination_hook(deps.subprocess.terminate_active_groups)
        solver = CliSolver(request, deps, capability.ok, ambient, budget, latch)
        search = Evolution(solver, deps, request.os_sandbox_active)

        def run(seed: str) -> EvalResult[OptimizerReceipt]:
            return (
                validate_seed(seed, request.corpus.skill_id)
                .bind(lambda _: search.search(seed, cases.ok))
                .bind(lambda winner: publish(request, deps, budget, seed, winner))
            )

        return load_seed(request, deps, request.run_dir.path.parents[2]).bind(run)


def create_optimizer_adapter() -> EvoSkillOptimizerAdapter:
    return EvoSkillOptimizerAdapter()
