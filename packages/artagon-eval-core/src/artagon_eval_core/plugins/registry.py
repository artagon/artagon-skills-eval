"""Lazy discovery and loading of optional evaluation adapters."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from expression import Error

from artagon_eval_core.domain.errors import AdapterUnavailableError, EvalResult
from artagon_eval_core.domain.primitives import NonEmptyStr, static_redacted_literal
from artagon_eval_core.plugins.contracts import (
    EP_BENCHMARKS,
    EP_OPTIMIZERS,
    EP_SINKS,
    BenchmarkAdapter,
    OptimizerAdapter,
    TelemetrySinkAdapter,
    is_benchmark_adapter,
    is_optimizer_adapter,
    is_telemetry_sink_adapter,
    list_installed_adapters,
    load_adapter,
)


def _load_safely[A](
    name: NonEmptyStr, extra: NonEmptyStr, loader: Callable[[], EvalResult[A]]
) -> EvalResult[A]:
    try:
        return loader()
    except Exception as exc:
        if isinstance(exc, MemoryError):
            raise
        return Error(
            AdapterUnavailableError(
                reason_code="adapter_load_failed",
                message=static_redacted_literal("Adapter failed during loading or validation"),
                adapter_name=name if name.strip() else "invalid-adapter",
                install_extra=extra if extra.strip() else "all-adapters",
            )
        )


def _optimizer_extra(name: NonEmptyStr) -> NonEmptyStr:
    if name in ("dspy-gepa", "optimize-anything", "pydsp"):
        return "dspy"
    return name


def _sink_extra(name: NonEmptyStr) -> NonEmptyStr:
    if name == "waza-outcome":
        return "waza"
    if name in ("langfuse-otlp", "otlp-json"):
        return "all-adapters"
    return name


@dataclass(frozen=True, slots=True)
class PluginRegistry:
    """Discover metadata on demand and import only the requested adapter."""

    def list_optimizers(self) -> tuple[str, ...]:
        return list_installed_adapters(EP_OPTIMIZERS)

    def list_benchmarks(self) -> tuple[str, ...]:
        return list_installed_adapters(EP_BENCHMARKS)

    def list_sinks(self) -> tuple[str, ...]:
        return list_installed_adapters(EP_SINKS)

    def get_optimizer(self, name: NonEmptyStr) -> EvalResult[OptimizerAdapter]:
        extra = _optimizer_extra(name)
        return _load_safely(
            name,
            extra,
            lambda: load_adapter(
                EP_OPTIMIZERS,
                name,
                install_extra=extra,
                protocol_guard=is_optimizer_adapter,
            ),
        )

    def get_benchmark(self, name: NonEmptyStr) -> EvalResult[BenchmarkAdapter]:
        return _load_safely(
            name,
            name,
            lambda: load_adapter(
                EP_BENCHMARKS,
                name,
                install_extra=name,
                protocol_guard=is_benchmark_adapter,
            ),
        )

    def get_sink(self, name: NonEmptyStr) -> EvalResult[TelemetrySinkAdapter]:
        extra = _sink_extra(name)
        return _load_safely(
            name,
            extra,
            lambda: load_adapter(
                EP_SINKS,
                name,
                install_extra=extra,
                protocol_guard=is_telemetry_sink_adapter,
            ),
        )
