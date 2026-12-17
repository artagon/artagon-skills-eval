"""Non-auto-loaded standalone pytest plugin for extracted artagon-agent-gen sdist verification.

Invoked explicitly outside the workspace via:
    python -m pytest --import-mode=importlib -p tests._support.standalone_pytest_plugin \\
        -m "not typing and not rust_e2e" --fail-on-skip tests
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Final

import pytest
from hypothesis import settings

_SKIPPED_KEY: pytest.StashKey[list[str]] = pytest.StashKey[list[str]]()
_CI_TRUTHY: Final[frozenset[str]] = frozenset({"1", "true", "yes"})


def register_hypothesis_profiles() -> None:
    """Register standard Hypothesis profiles (dev, ci, thorough, nightly) with deadline=None."""
    settings.register_profile("dev", max_examples=50, deadline=None)
    settings.register_profile(
        "ci",
        max_examples=100,
        derandomize=True,
        stateful_step_count=15,
        deadline=None,
    )
    settings.register_profile("thorough", max_examples=1000, deadline=None)
    settings.register_profile(
        "nightly",
        max_examples=200,
        stateful_step_count=50,
        deadline=None,
    )


def resolve_hypothesis_profile() -> str:
    """Resolve active profile from HYPOTHESIS_PROFILE, falling back to ci when CI is truthy else dev."""
    configured = os.environ.get("HYPOTHESIS_PROFILE", "").strip()
    if configured:
        return configured
    if os.environ.get("CI", "").strip().lower() in _CI_TRUTHY:
        return "ci"
    return "dev"


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--fail-on-skip",
        action="store_true",
        default=False,
        help="Fail the pytest session if any test is skipped.",
    )


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    config.stash[_SKIPPED_KEY] = []
    for marker in (
        "property: Hypothesis property-based test",
        "typing: Compile-time negative typing contract test",
        "rust_e2e: Live Rust hook runtime E2E test",
    ):
        config.addinivalue_line("markers", marker)
    register_hypothesis_profiles()
    cli_profile = config.getoption("--hypothesis-profile", default=None)
    if not cli_profile:
        settings.load_profile(resolve_hypothesis_profile())


def pytest_ignore_collect(collection_path: Path, config: pytest.Config) -> bool:
    """Never collect immutable upstream test fixtures inside tests/fixtures/."""
    _ = config
    return "fixtures" in collection_path.parts


class _StandaloneFailOnSkipPlugin:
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
            self._config.getoption("--fail-on-skip")
            and skipped
            and exitstatus
            in {
                int(pytest.ExitCode.OK),
                int(pytest.ExitCode.NO_TESTS_COLLECTED),
            }
        ):
            session.exitstatus = pytest.ExitCode.TESTS_FAILED


def pytest_sessionstart(session: pytest.Session) -> None:
    _ = session.config.pluginmanager.register(
        _StandaloneFailOnSkipPlugin(session.config), name="standalone_fail_on_skip"
    )
