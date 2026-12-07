"""Pluggy optimizer adapter for the `dspy-gepa`, `optimize-anything`, and `pydsp` modes."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from importlib import import_module, metadata
from types import MappingProxyType, ModuleType
from typing import Final, Literal

from expression import Error, Ok

from artagon_eval_core.domain.errors import EvalResult, SchemaUsageError
from artagon_eval_core.domain.primitives import static_redacted_literal
from artagon_eval_core.plugins.contracts import (
    AdapterRuntimeDeps,
    OptimizerReceipt,
    OptimizerRequest,
    opt_hookimpl,
)
from artagon_eval_core.runtime.latch import CampaignAbortLatch
from artagon_eval_core.runtime.patch import is_valid_skill_patch_target
from artagon_eval_dspy.dspy_module import INSTALL_EXTRA, SdkName, require_sdks
from artagon_eval_dspy.evaluation import LmTaskEvaluator, ReflectiveLmProposer
from artagon_eval_dspy.gepa_runner import (
    RunnerComponents,
    enforce_sandbox_policy,
    run_gepa_search,
)
from artagon_eval_dspy.lm_engine import (
    LmCompletion,
    LmEngineConfig,
    SubscriptionCliLm,
    open_subscription_lm,
)
from artagon_eval_dspy.quarantine import QuarantinedDatasetView, build_quarantined_view

__all__ = [
    "MODE_SDKS",
    "ComponentsFactory",
    "DSPyOptimizerAdapter",
    "OptimizerMode",
    "create_dspy_gepa_adapter",
    "create_optimize_anything_adapter",
    "create_pydsp_adapter",
]

type OptimizerMode = Literal["dspy-gepa", "optimize-anything", "pydsp"]
type ComponentsFactory = Callable[[OptimizerMode, LmCompletion], EvalResult[RunnerComponents]]

MODE_SDKS: Final[Mapping[OptimizerMode, tuple[SdkName, ...]]] = MappingProxyType(
    {"dspy-gepa": ("dspy", "gepa"), "optimize-anything": ("gepa",), "pydsp": ()}
)


def _host_environ() -> Mapping[str, str]:
    return MappingProxyType(dict(os.environ))


def _mismatch() -> SchemaUsageError:
    return SchemaUsageError(
        reason_code="adapter_name_mismatch",
        message=static_redacted_literal("Optimizer request targets a different adapter"),
    )


@dataclass(frozen=True, slots=True)
class DSPyOptimizerAdapter:
    """Subscription-only optimizer; `components=None` selects the SDK-gated live LM path."""

    name: str
    install_extra: str = INSTALL_EXTRA
    ambient_env: Callable[[], Mapping[str, str]] = _host_environ
    components: ComponentsFactory | None = None
    sdk_importer: Callable[[str], ModuleType] = import_module
    sdk_version_of: Callable[[str], str] = metadata.version

    def _mode(self, request: OptimizerRequest) -> EvalResult[OptimizerMode]:
        match request.adapter_name:
            case "dspy-gepa" | "optimize-anything" | "pydsp" as mode if mode == self.name:
                return Ok(mode)
            case (
                "dspy-gepa" | "optimize-anything" | "pydsp" | "skillopt" | "evoskill" | "skillspec"
            ):
                return Error(_mismatch())

    def _live_components(
        self, mode: OptimizerMode, lm: LmCompletion
    ) -> EvalResult[RunnerComponents]:
        return require_sdks(
            MODE_SDKS[mode],
            adapter_name=mode,
            importer=self.sdk_importer,
            version_of=self.sdk_version_of,
        ).map(
            lambda _: RunnerComponents(
                proposer=ReflectiveLmProposer(lm), evaluator=LmTaskEvaluator(lm)
            )
        )

    def _components(self, mode: OptimizerMode, lm: LmCompletion) -> EvalResult[RunnerComponents]:
        factory = self.components
        return self._live_components(mode, lm) if factory is None else factory(mode, lm)

    def _open_lm(
        self, request: OptimizerRequest, deps: AdapterRuntimeDeps, latch: CampaignAbortLatch
    ) -> EvalResult[SubscriptionCliLm]:
        config = LmEngineConfig(
            harness=request.harness,
            cwd=request.run_dir.path,
            model=request.model,
            effort=request.effort,
        )
        return open_subscription_lm(
            subprocess=deps.subprocess,
            scrubber=deps.scrubber,
            ambient_env=self.ambient_env(),
            config=config,
            max_cli_launches=request.max_cli_launches,
            latch=latch,
        )

    def _run(
        self,
        request: OptimizerRequest,
        deps: AdapterRuntimeDeps,
        mode: OptimizerMode,
        view: QuarantinedDatasetView,
    ) -> EvalResult[OptimizerReceipt]:
        latch = CampaignAbortLatch()
        latch.register_termination_hook(deps.subprocess.terminate_active_groups)
        return self._open_lm(request, deps, latch).bind(
            lambda lm: self._components(mode, lm).bind(
                lambda parts: run_gepa_search(request, deps, view, parts, lambda: lm.launches_used)
            )
        )

    @opt_hookimpl
    def run_optimization(
        self,
        request: OptimizerRequest,
        deps: AdapterRuntimeDeps,
    ) -> EvalResult[OptimizerReceipt]:
        if not is_valid_skill_patch_target(request.skill_rel_dir):
            return Error(
                SchemaUsageError(
                    reason_code="invalid_skill_patch_target",
                    message=static_redacted_literal("Skill path is not an eligible patch target"),
                )
            )
        return self._mode(request).bind(
            lambda mode: (
                enforce_sandbox_policy(request)
                .bind(lambda _: build_quarantined_view(request.corpus))
                .bind(lambda view: self._run(request, deps, mode, view))
            )
        )


def create_dspy_gepa_adapter() -> DSPyOptimizerAdapter:
    return DSPyOptimizerAdapter(name="dspy-gepa")


def create_optimize_anything_adapter() -> DSPyOptimizerAdapter:
    return DSPyOptimizerAdapter(name="optimize-anything")


def create_pydsp_adapter() -> DSPyOptimizerAdapter:
    return DSPyOptimizerAdapter(name="pydsp")
