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
from artagon_eval_skillopt.pin_tree import SleepTreeReceipt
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
        receipt = SleepTreeReceipt(
            version="0.2.0",
            sha256="a" * 64,
            files=2,
            root=Path("/verified/skillopt_sleep"),
            sources=(("__init__.py", b""), ("__main__.py", b"")),
        )
        assert isolated_main._invoke(("dry-run", "--json"), receipt) == 0
    finally:
        os.chdir(original)
    assert seen[:3] == ["dry-run", "--backend", "mock"]
    assert seen[-1] == "--json"


@pytest.mark.parametrize("suffix", ["pyc", "so", "pyd", "pth"])
def test_installed_tree_rejects_compiled_or_import_hook_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, suffix: str
) -> None:
    (tmp_path / "module.py").write_text("value = 1\n", encoding="utf-8")
    (tmp_path / f"tampered.{suffix}").write_bytes(b"tampered")
    monkeypatch.setattr("artagon_eval_skillopt.pin_tree._package_root", lambda: tmp_path)
    from artagon_eval_skillopt.pin_tree import locate_installed_sleep_tree

    assert isinstance(locate_installed_sleep_tree(), Error)


def test_installed_tree_permits_pycache_bytecode_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "module.py").write_text("value = 1\n", encoding="utf-8")
    pycache = tmp_path / "__pycache__"
    pycache.mkdir()
    (pycache / "module.cpython-312.pyc").write_bytes(b"bytecode")
    monkeypatch.setattr("artagon_eval_skillopt.pin_tree._package_root", lambda: tmp_path)
    from artagon_eval_skillopt.pin_tree import locate_installed_sleep_tree

    located = locate_installed_sleep_tree()
    assert isinstance(located, Ok)
    assert located.ok.files == ("module.py",)


def test_nix_python_wrapper_no_user_site_is_permitted_only_when_truthy() -> None:
    assert not isolated_main._has_unsafe_python_env({"PYTHONNOUSERSITE": "true"})
    assert not isolated_main._has_unsafe_python_env({"PYTHONNOUSERSITE": "1"})
    assert isolated_main._has_unsafe_python_env({"PYTHONNOUSERSITE": "0"})
    assert isolated_main._has_unsafe_python_env({"PYTHONPATH": "test-fixture"})


@pytest.mark.parametrize("key", ["PYTHONPATH", "PYTHONSTARTUP", "PYTHONINSPECT", "PYTHONUSERBASE"])
def test_interpreter_overrides_fail_before_spawn(key: str) -> None:
    runner = RecordingRunner()
    result = run_sleep(("dry-run",), runner=runner, ambient={key: "test-fixture"})
    assert isinstance(result, Error)
    assert result.error.exit_code == 5
    assert runner.requests == []
