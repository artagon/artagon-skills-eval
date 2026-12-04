"""Pluggy entry points: Waza benchmark adapter and `waza-outcome` telemetry sink."""

from __future__ import annotations

import os
import platform
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, assert_never

from expression import Error
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.plugins.contracts import (
    AdapterRuntimeDeps,
    BenchmarkReceipt,
    BenchmarkRequest,
    OfflineScoringReceipt,
    OfflineScoringRequest,
    SkillSpecBenchmarkParams,
    TelemetryExportReceipt,
    TelemetryExportRequest,
    WazaBenchmarkParams,
    bench_hookimpl,
    sink_hookimpl,
)
from artagon_eval_waza._errors import schema_error

__all__ = [
    "WazaBenchmarkAdapter",
    "WazaOutcomeSinkAdapter",
    "create_benchmark_adapter",
    "create_sink_adapter",
    "host_platform_key",
]


_MACHINE_ALIASES: Final[Mapping[str, str]] = MappingProxyType(
    {"aarch64": "arm64", "amd64": "x86_64"}
)


def host_platform_key() -> str:
    """Pin artifact key such as `darwin-arm64` or `linux-x86_64` (read at call time only)."""
    machine = platform.machine().lower()
    return f"{sys.platform}-{_MACHINE_ALIASES.get(machine, machine)}"


def _ambient_env() -> HashTrieMap[str, str]:
    return HashTrieMap(dict(os.environ))


@dataclass(frozen=True, slots=True)
class WazaBenchmarkAdapter:
    name: str = "waza"
    install_extra: str = "waza"

    @bench_hookimpl
    def run_benchmark(
        self,
        request: BenchmarkRequest,
        deps: AdapterRuntimeDeps,
    ) -> EvalResult[BenchmarkReceipt]:
        from artagon_eval_waza.runner import run_waza_benchmark

        params = request.params
        match params:
            case WazaBenchmarkParams():
                return run_waza_benchmark(
                    request,
                    params,
                    deps,
                    ambient_env=_ambient_env(),
                    platform_key=host_platform_key(),
                )
            case SkillSpecBenchmarkParams():
                return Error(schema_error("benchmark_params_mismatch"))
            case _:
                assert_never(params)


@dataclass(frozen=True, slots=True)
class WazaOutcomeSinkAdapter:
    name: str = "waza-outcome"
    install_extra: str = "waza"

    @sink_hookimpl
    def export_traces(
        self,
        request: TelemetryExportRequest,
        deps: AdapterRuntimeDeps,
    ) -> EvalResult[TelemetryExportReceipt]:
        from artagon_eval_waza.exporter.outcome import export_waza_outcome

        if request.sink_name != "waza-outcome":
            return Error(schema_error("sink_name_mismatch"))
        return export_waza_outcome(request, deps)

    @sink_hookimpl
    def score_offline(
        self,
        request: OfflineScoringRequest,
        deps: AdapterRuntimeDeps,
    ) -> EvalResult[OfflineScoringReceipt]:
        from artagon_eval_waza.exporter.scoring import score_traces

        _ = deps  # Offline scoring is pure: no ports, no predict_fn, no LLM calls.
        return score_traces(request)


def create_benchmark_adapter() -> WazaBenchmarkAdapter:
    return WazaBenchmarkAdapter()


def create_sink_adapter() -> WazaOutcomeSinkAdapter:
    return WazaOutcomeSinkAdapter()
