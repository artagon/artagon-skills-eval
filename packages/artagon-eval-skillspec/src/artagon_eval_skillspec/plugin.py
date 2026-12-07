"""Pluggy adapters for the pinned SkillSpec benchmark and the Phase-1 search optimizer."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import assert_never

from expression import NOTHING, Error, Option, Some

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import static_redacted_literal
from artagon_eval_core.plugins.contracts import (
    AdapterRuntimeDeps,
    BenchmarkReceipt,
    BenchmarkRequest,
    OptimizerReceipt,
    OptimizerRequest,
    SkillSpecBenchmarkParams,
    WazaBenchmarkParams,
    bench_hookimpl,
    opt_hookimpl,
)
from artagon_eval_skillspec._common import (
    EnvProvider,
    PlatformProvider,
    host_environment,
    host_platform_key,
    unavailable,
    usage,
)
from artagon_eval_skillspec.phase1_models import (
    IntentMutatorPort,
    Phase1SearchConfig,
    RepeatScorerPort,
)
from artagon_eval_skillspec.phase1_operators import DeterministicIntentMutator
from artagon_eval_skillspec.phase1_search import Phase1Runtime, run_phase1_search
from artagon_eval_skillspec.pin_runner import SkillSpecRuntime, run_pinned_benchmark


@dataclass(frozen=True, slots=True)
class SkillSpecBenchmarkAdapter:
    """Runs the SHA-256 and version pinned read-only `skillspec` Rust CLI."""

    name: str = "skillspec"
    install_extra: str = "skillspec"
    ambient_env: EnvProvider = host_environment
    platform_key: PlatformProvider = host_platform_key

    @bench_hookimpl
    def run_benchmark(
        self,
        request: BenchmarkRequest,
        deps: AdapterRuntimeDeps,
    ) -> EvalResult[BenchmarkReceipt]:
        match request.params:
            case SkillSpecBenchmarkParams() as params:
                runtime = SkillSpecRuntime(
                    ambient_env=self.ambient_env, platform_key=self.platform_key
                )
                return run_pinned_benchmark(request, params, deps, runtime)
            case WazaBenchmarkParams():
                return Error(
                    usage(
                        "unsupported_benchmark_params",
                        static_redacted_literal("SkillSpec adapter accepts only skillspec params"),
                    )
                )
        assert_never(request.params)


@dataclass(frozen=True, slots=True)
class SkillSpecOptimizerAdapter:
    """Phase-1 four-operator search. It stages an unpromoted patch and never auto-promotes."""

    name: str = "skillspec"
    install_extra: str = "skillspec"
    scorer: Option[RepeatScorerPort] = NOTHING
    mutator: IntentMutatorPort = field(default_factory=DeterministicIntentMutator)
    config: Phase1SearchConfig = field(default_factory=Phase1SearchConfig)
    ambient_env: EnvProvider = host_environment

    def _search(
        self, request: OptimizerRequest, deps: AdapterRuntimeDeps
    ) -> EvalResult[OptimizerReceipt]:
        match self.scorer:
            case Some(scorer):
                runtime = Phase1Runtime(
                    scorer=scorer,
                    mutator=self.mutator,
                    config=self.config,
                    ambient_env=self.ambient_env,
                )
                return run_phase1_search(request, deps, runtime).map(
                    lambda outcome: outcome.receipt
                )
            case _:
                return Error(
                    unavailable(
                        "skillspec_scorer_not_configured",
                        static_redacted_literal(
                            "SkillSpec Phase-1 search needs an injected repeat scorer"
                        ),
                    )
                )

    @opt_hookimpl
    def run_optimization(
        self,
        request: OptimizerRequest,
        deps: AdapterRuntimeDeps,
    ) -> EvalResult[OptimizerReceipt]:
        match request.adapter_name:
            case "skillspec":
                return self._search(request, deps)
            case "dspy-gepa" | "optimize-anything" | "pydsp" | "skillopt" | "evoskill":
                return Error(
                    usage(
                        "unsupported_optimizer_adapter",
                        static_redacted_literal("SkillSpec optimizer accepts only skillspec"),
                    )
                )
        assert_never(request.adapter_name)


def create_benchmark_adapter() -> SkillSpecBenchmarkAdapter:
    return SkillSpecBenchmarkAdapter()


def create_optimizer_adapter() -> SkillSpecOptimizerAdapter:
    return SkillSpecOptimizerAdapter()
