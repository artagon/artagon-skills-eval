"""Offline checks for the sleep authorization and isolated launch boundary."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from expression import Error, Ok
from hypothesis import given, strategies as st

from artagon_eval_core.domain.errors import AdapterUnavailableError, EvalResult
from artagon_eval_core.ports.effects import SubprocessRequest, SubprocessResult
from artagon_eval_core.ports.fakes import FakeSubprocessPort
from artagon_eval_skillopt import isolated_main
from artagon_eval_skillopt.cli import run_sleep
from artagon_eval_skillopt.pin import load_packaged_pin
from artagon_eval_skillopt.sleep_policy import authorize_sleep_tokens


class RecordingRunner(FakeSubprocessPort):
    def __init__(self, code: int = 0) -> None:
        super().__init__()
        self.code = code

    def run(self, request: SubprocessRequest) -> EvalResult[SubprocessResult]:
        self.requests.append(request)
        assert request.cwd.is_dir()
        assert request.env["HOME"] == str(request.cwd)
        assert request.env["TMPDIR"] == str(request.cwd)
        return Ok(
            SubprocessResult(
                returncode=self.code,
                stdout="private",
                stderr="private",
                timed_out=False,
                duration_ms=0.0,
            )
        )


@pytest.mark.property
@given(st.text())
def test_only_exact_reviewed_options_are_allowed(option: str) -> None:
    pin = load_packaged_pin()
    assert isinstance(pin, Ok)
    result = authorize_sleep_tokens(pin.ok, ("dry-run", option))
    assert isinstance(result, Ok) == (option == "--json")


@pytest.mark.parametrize(
    "tokens",
    [
        ("dry-run", "--back=claude"),
        ("dry-run", "--tasks-file", "x"),
        ("dry-run", "--auto-adopt"),
        ("run",),
        (),
    ],
)
def test_refusal_does_not_spawn(tokens: tuple[str, ...]) -> None:
    runner = RecordingRunner()
    assert isinstance(run_sleep(tokens, runner=runner, ambient={}), Error)
    assert runner.requests == []


def test_safe_launch_uses_private_directory_and_does_not_echo(
    capsys: pytest.CaptureFixture[str],
) -> None:
    runner = RecordingRunner()
    assert isinstance(run_sleep(("dry-run",), runner=runner, ambient={}), Ok)
    request = runner.requests[0]
    assert request.argv == (
        sys.executable,
        "-I",
        "-m",
        "artagon_eval_skillopt.isolated_main",
        "dry-run",
    )
    assert not Path(request.cwd).exists()
    assert capsys.readouterr().out == ""
    assert capsys.readouterr().err == ""


def test_missing_dependency_maps_to_69() -> None:
    result = run_sleep(("dry-run",), runner=RecordingRunner(69), ambient={})
    assert isinstance(result, Error)
    assert isinstance(result.error, AdapterUnavailableError)
    assert result.error.exit_code == 69
    assert result.error.install_extra == "skillopt"


def test_billing_guard_precedes_spawn() -> None:
    runner = RecordingRunner()
    result = run_sleep(("dry-run",), runner=runner, ambient={"OPENAI_API_KEY": "canary"})
    assert isinstance(result, Error)
    assert result.error.exit_code == 4
    assert runner.requests == []


def test_child_supplies_empty_reviewed_tasks_and_mock_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = Path.cwd()
    seen: list[str] = []
    monkeypatch.setenv("HOME", str(original))
    monkeypatch.setenv("TMPDIR", str(original))
    for key in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(key, str(original))

    def upstream(argv: list[str] | None = None) -> int:
        assert argv is not None
        seen.extend(argv)
        assert os.environ["HOME"] == str(Path.cwd())
        tasks = Path(argv[argv.index("--tasks-file") + 1])
        assert json.loads(tasks.read_text(encoding="utf-8")) == {"reviewed": True, "tasks": []}
        return 0

    monkeypatch.setattr(
        isolated_main.importlib, "import_module", lambda _: SimpleNamespace(main=upstream)
    )
    try:
        assert isolated_main._invoke(("dry-run", "--json")) == 0
    finally:
        os.chdir(original)
    assert seen[:3] == ["dry-run", "--backend", "mock"]
    assert seen[-1] == "--json"


@pytest.mark.parametrize("key", ["PYTHONPATH", "PYTHONSTARTUP", "PYTHONINSPECT", "PYTHONUSERBASE"])
def test_interpreter_overrides_fail_before_spawn(key: str) -> None:
    runner = RecordingRunner()
    result = run_sleep(("dry-run",), runner=runner, ambient={key: "test-fixture"})
    assert isinstance(result, Error)
    assert result.error.exit_code == 5
    assert runner.requests == []
