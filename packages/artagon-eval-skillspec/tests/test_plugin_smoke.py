"""Smoke tests verifying artagon-eval-skillspec Pluggy entry-point discovery and hook wiring."""

from __future__ import annotations

import dataclasses

import pluggy
import pytest
from expression import Error, Ok

from artagon_eval_core.plugins.contracts import (
    EP_BENCHMARKS,
    EP_OPTIMIZERS,
    BenchmarkAdapter,
    OptimizerAdapter,
    is_benchmark_adapter,
    is_optimizer_adapter,
    list_installed_adapters,
    load_adapter,
)
from artagon_eval_skillspec import __version__
from artagon_eval_skillspec.plugin import (
    SkillSpecBenchmarkAdapter,
    SkillSpecOptimizerAdapter,
    create_benchmark_adapter,
    create_optimizer_adapter,
)


def test_skillspec_entry_points_load_cleanly() -> None:
    assert "skillspec" in list_installed_adapters(EP_BENCHMARKS)
    assert "skillspec" in list_installed_adapters(EP_OPTIMIZERS)

    bench = load_adapter(
        EP_BENCHMARKS, "skillspec", install_extra="skillspec", protocol_guard=is_benchmark_adapter
    )
    opt = load_adapter(
        EP_OPTIMIZERS, "skillspec", install_extra="skillspec", protocol_guard=is_optimizer_adapter
    )
    assert isinstance(bench, Ok)
    assert isinstance(opt, Ok)
    assert isinstance(bench.ok, SkillSpecBenchmarkAdapter)
    assert isinstance(opt.ok, SkillSpecOptimizerAdapter)


def test_factories_return_frozen_named_adapters() -> None:
    bench, opt = create_benchmark_adapter(), create_optimizer_adapter()
    assert (bench.name, bench.install_extra) == ("skillspec", "skillspec")
    assert (opt.name, opt.install_extra) == ("skillspec", "skillspec")
    assert is_benchmark_adapter(bench)
    assert is_optimizer_adapter(opt)
    assert opt.scorer.is_none()
    with pytest.raises(dataclasses.FrozenInstanceError):
        bench.name = "other"  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        opt.name = "other"  # type: ignore[misc]


def test_package_version_matches_distribution() -> None:
    assert __version__ == "0.2.0"


def test_benchmark_hookimpl_matches_core_hookspec(support) -> None:  # type: ignore[no-untyped-def]
    manager = pluggy.PluginManager(EP_BENCHMARKS)
    manager.add_hookspecs(BenchmarkAdapter)
    manager.register(create_benchmark_adapter())
    manager.check_pending()

    bundle, deps = support.ports()
    result = manager.hook.run_benchmark(request=support.benchmark_request("validate"), deps=deps)

    # No pin file exists on the empty fake filesystem, so the adapter fails closed.
    assert isinstance(result, Error)
    assert result.error.kind in {"schema_usage", "billing_guard"}
    assert bundle.subprocess.requests == []


def test_optimizer_hookimpl_matches_core_hookspec(support) -> None:  # type: ignore[no-untyped-def]
    manager = pluggy.PluginManager(EP_OPTIMIZERS)
    manager.add_hookspecs(OptimizerAdapter)
    manager.register(create_optimizer_adapter())
    manager.check_pending()

    _, deps = support.ports()
    result = manager.hook.run_optimization(request=support.optimizer_request(), deps=deps)

    # The entry-point adapter has no scorer injected, so it fails closed with exit 69.
    assert isinstance(result, Error)
    assert result.error.reason_code == "skillspec_scorer_not_configured"
    assert int(result.error.exit_code) == 69
