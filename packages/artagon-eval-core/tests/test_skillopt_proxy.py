"""Contract tests for the lazy skillopt CLI proxy."""

from __future__ import annotations

import json
from collections.abc import Callable

import pytest
from expression import Error, Ok
from typer.testing import CliRunner

from artagon_eval_core.cli.skillopt_proxy import app
from artagon_eval_core.domain.errors import EvalResult, IsolationTamperError
from artagon_eval_core.domain.primitives import static_redacted_literal
from artagon_eval_core.plugins import loader
from artagon_eval_core.plugins.contracts import (
    AdapterRuntimeDeps,
    OptimizerReceipt,
    OptimizerRequest,
)


class FakeOptimizer:
    name = "skillopt"
    install_extra = "skillopt"

    def __init__(self) -> None:
        self.tokens: tuple[str, ...] = ()

    def run_optimization(
        self, request: OptimizerRequest, deps: AdapterRuntimeDeps
    ) -> EvalResult[OptimizerReceipt]:
        raise AssertionError("optimization must not run")

    def run_sleep(self, tokens: tuple[str, ...]) -> EvalResult[None]:
        self.tokens = tokens
        if "--auto-adopt" in tokens:
            return Error(
                IsolationTamperError(
                    reason_code="forbidden_token",
                    message=static_redacted_literal("Forbidden token"),
                )
            )
        return Ok(None)


class FakeEntryPoint:
    name = "skillopt"

    class Distribution:
        name = "artagon-eval-skillopt"

    dist = Distribution()

    def __init__(self, factory: Callable[[], object]) -> None:
        self.factory = factory

    def load(self) -> Callable[[], object]:
        return self.factory


def test_missing_adapter_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_entries(*, group: str) -> tuple[FakeEntryPoint, ...]:
        return ()

    monkeypatch.setattr(loader.importlib.metadata, "entry_points", no_entries)
    for args in (["status"], ["dry-run"], []):
        result = CliRunner().invoke(app, args)
        assert result.exit_code == 69
        assert json.loads(result.stdout)["reason_code"] == "optional_dependency_missing"
        assert "optional_dependency_missing" in result.stderr


def test_installed_adapter_preserves_arguments_and_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = FakeOptimizer()

    def entries(*, group: str) -> tuple[FakeEntryPoint, ...]:
        return (FakeEntryPoint(lambda: adapter),)

    monkeypatch.setattr(loader.importlib.metadata, "entry_points", entries)
    runner = CliRunner()
    status_result = runner.invoke(app, ["status"])
    assert status_result.exit_code == 0
    assert json.loads(status_result.stdout)["data"]["available"] is True
    tokens = ("--duration", "value with spaces", "--other=two words", "--", "-x")
    result = runner.invoke(app, ["dry-run", *tokens])
    assert result.exit_code == 0
    assert adapter.tokens == tokens
    rejected = runner.invoke(app, ["dry-run", "--auto-adopt"])
    assert rejected.exit_code == 5
    assert adapter.tokens == ("--auto-adopt",)
    assert "forbidden_token" in rejected.stderr


def test_help_does_not_load_adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_if_loaded(*, group: str) -> tuple[FakeEntryPoint, ...]:
        raise AssertionError("help must not discover adapters")

    monkeypatch.setattr(loader.importlib.metadata, "entry_points", fail_if_loaded)
    result = CliRunner().invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "status" in result.stdout
    assert "dry-run" in result.stdout
