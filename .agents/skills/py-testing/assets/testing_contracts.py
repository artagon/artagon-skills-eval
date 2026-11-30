"""Canonical testing contracts: StashKey --fail-on-skip, Hypothesis profiles, structural fakes."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Final, Protocol, assert_type

import pytest
from hypothesis import settings

_SKIPPED_KEY: Final[pytest.StashKey[list[str]]] = pytest.StashKey[list[str]]()
_CI_TRUTHY: Final[frozenset[str]] = frozenset({"1", "true", "yes"})


def register_hypothesis_profiles() -> None:
    """Register dev, ci, and thorough Hypothesis profiles with deadline=None."""
    settings.register_profile("dev", max_examples=50, deadline=None)
    settings.register_profile("ci", max_examples=100, derandomize=True, deadline=None)
    settings.register_profile("thorough", max_examples=1000, deadline=None)


def resolve_hypothesis_profile(env: Mapping[str, str]) -> str:
    """Resolve active profile from injected env (HYPOTHESIS_PROFILE, CI=1 -> ci, else dev)."""
    configured = env.get("HYPOTHESIS_PROFILE", "").strip()
    if configured:
        return configured
    if env.get("CI", "").strip().lower() in _CI_TRUTHY:
        return "ci"
    return "dev"


def configure_fail_on_skip_and_profiles(
    config: pytest.Config, env: Mapping[str, str]
) -> None:
    """Initialize StashKey skip storage and honor CLI --hypothesis-profile overrides."""
    config.stash[_SKIPPED_KEY] = []
    register_hypothesis_profiles()
    cli_profile: object = config.getoption("--hypothesis-profile", default=None)
    if not cli_profile:
        settings.load_profile(resolve_hypothesis_profile(env))


class FailOnSkipPlugin:
    """Session-isolated --fail-on-skip plugin preserving fatal pytest exit codes."""

    def __init__(self, config: pytest.Config) -> None:
        self._config = config

    @pytest.hookimpl(trylast=True)
    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        if report.skipped and not hasattr(report, "wasxfail"):
            self._config.stash[_SKIPPED_KEY].append(report.nodeid)

    @pytest.hookimpl(trylast=True)
    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if (
            report.skipped
            and not hasattr(report, "wasxfail")
            and report.when in ("setup", "call", "teardown")
        ):
            self._config.stash[_SKIPPED_KEY].append(report.nodeid)

    def pytest_sessionfinish(self, session: pytest.Session, exitstatus: int) -> None:
        skipped = self._config.stash[_SKIPPED_KEY]
        if (
            bool(self._config.getoption("--fail-on-skip"))
            and skipped
            and exitstatus in {int(pytest.ExitCode.OK), int(pytest.ExitCode.NO_TESTS_COLLECTED)}
        ):
            session.exitstatus = pytest.ExitCode.TESTS_FAILED


class ClockPort(Protocol):
    """Pure effect port for deterministic UTC and monotonic time."""

    def now_utc(self) -> datetime: ...

    def monotonic(self) -> float: ...


class FakeClock:
    """Structural in-memory clock fake (never subclasses ClockPort)."""

    def __init__(self, start: datetime | None = None) -> None:
        self._now = start or datetime(2026, 1, 1, tzinfo=UTC)
        self._mono = 0.0

    def now_utc(self) -> datetime:
        return self._now

    def monotonic(self) -> float:
        return self._mono

    def advance(self, seconds: float) -> None:
        self._now = self._now + timedelta(seconds=seconds)
        self._mono += seconds


def verify_fake_clock_conformance() -> ClockPort:
    fake = FakeClock()
    checked = assert_type(fake.now_utc(), datetime)
    _ = checked
    return fake
