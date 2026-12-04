"""Runner modes: mock plumbing, pinned copilot-sdk execution, and harness-eval protocol."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from expression import NOTHING, Error, Ok, Some
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import (
    BillingGuardError,
    EvalResult,
    IsolationTamperError,
    MultiplexerError,
)
from artagon_eval_core.plugins.contracts import WazaBenchmarkParams
from artagon_eval_waza.runner import run_waza_benchmark
from artagon_eval_waza.runner.copilot_sdk import build_copilot_sdk_argv
from artagon_eval_waza.runner.harness import HARNESS_PROTOCOL_NAME

if TYPE_CHECKING:
    from conftest import WazaEnv

SPLIT_SUITE = "name: demo\nconfig:\n  trials_per_task: {trials}\n  model: {model}\ntasks: [tasks/a.yaml, tasks/b.yaml]\n"
TASK_A = "id: a\nsplit: train\ninputs: {prompt: 'do a'}\n"
TASK_B = "id: b\nsplit: validation\ninputs: {prompt: 'do b'}\n"


def _split_env(env: WazaEnv, *, trials: int = 1, model: str = "auto") -> None:
    env.put_eval(
        SPLIT_SUITE.format(trials=trials, model=model),
        {"tasks/a.yaml": TASK_A, "tasks/b.yaml": TASK_B},
    )


def _run_argv(env: WazaEnv, model: str | None) -> tuple[str, ...]:
    base = (
        str(env.BINARY),
        "run",
        str(env.REPO / env.EVAL_REL),
        "--output",
        str(env.outcome_path()),
    )
    return base if model is None else (*base, "--model", model)


def _prime_copilot(
    env: WazaEnv, model: str | None, *, returncode: int = 0, outcome: bool = True
) -> None:
    env.install_binary()
    env.ports.subprocess.results[_run_argv(env, model)] = env.result("done", returncode)
    if outcome:
        env.ports.fs.files[env.outcome_path()] = (env.FIXTURES / "sample_outcome.json").read_bytes()


def test_mock_mode_is_plumbing_only(waza_env: WazaEnv) -> None:
    result = waza_env.run(waza_env.request(waza_mode="mock"))
    assert isinstance(result, Ok)
    receipt = result.ok
    assert receipt.adapter_name == "waza"
    assert receipt.plumbing_only is True
    assert receipt.cli_launches_used == 0
    assert receipt.splits_executed == ()
    assert receipt.summary_metrics["unsplit_tasks"] == 1
    assert receipt.summary_metrics["graders_compiled"] == 2
    assert waza_env.ports.subprocess.requests == []
    assert waza_env.ports.fs.files.keys() == {
        waza_env.REPO / waza_env.EVAL_REL,
        waza_env.REPO / "evals/sample/tasks/task-01.yaml",
    }


def test_mock_mode_reports_splits_for_v2_suite(empty_env: WazaEnv) -> None:
    _split_env(empty_env)
    result = empty_env.run(empty_env.request(waza_mode="mock"))
    assert isinstance(result, Ok)
    assert result.ok.splits_executed == ("train", "val")


def test_copilot_sdk_requires_split_labels_unless_opted_in(waza_env: WazaEnv) -> None:
    _prime_copilot(waza_env, "claude-sonnet-4")
    strict = waza_env.run(waza_env.request(waza_mode="copilot-sdk"))
    assert isinstance(strict, Error)
    assert strict.error.reason_code == "invalid_task_split"
    assert waza_env.ports.subprocess.requests == []
    legacy = waza_env.run(waza_env.request(waza_mode="copilot-sdk", allow_unsplit_v1=True))
    assert isinstance(legacy, Ok), legacy
    assert legacy.ok.plumbing_only is False
    assert legacy.ok.cli_launches_used == 1
    assert legacy.ok.summary_metrics["outcome_pass_rate"] == 1.0
    assert legacy.ok.summary_metrics["outcome_succeeded"] == 1


def test_copilot_sdk_executes_pinned_binary_with_clean_env(empty_env: WazaEnv) -> None:
    _split_env(empty_env, model="gpt-5")
    _prime_copilot(empty_env, "gpt-5")
    ambient = {"PATH": empty_env.SAFE_PATH, "HOME": "/home/u", "GITHUB_TOKEN": "x", "LANG": "C"}
    result = empty_env.run(empty_env.request(waza_mode="copilot-sdk"), ambient=ambient)
    assert isinstance(result, Ok), result
    assert result.ok.splits_executed == ("train", "val")
    assert result.ok.cli_launches_used == 2
    probe, launch = empty_env.ports.subprocess.requests
    assert probe.argv == (str(empty_env.BINARY), "--version")
    assert launch.argv == _run_argv(empty_env, "gpt-5")
    assert launch.cwd == empty_env.run_dir.path
    assert set(launch.env.keys()) == {"PATH", "LANG"}


@pytest.mark.parametrize("sentinel", ["auto", "default", '""'])
def test_copilot_sdk_never_forwards_model_sentinels(empty_env: WazaEnv, sentinel: str) -> None:
    _split_env(empty_env, model=sentinel)
    _prime_copilot(empty_env, None)
    result = empty_env.run(empty_env.request(waza_mode="copilot-sdk"))
    assert isinstance(result, Ok), result
    launch = empty_env.ports.subprocess.requests[-1]
    assert "--model" not in launch.argv
    assert all(token.lower() not in {"auto", "default", ""} for token in launch.argv)


def test_copilot_sdk_request_model_wins(empty_env: WazaEnv) -> None:
    _split_env(empty_env, model="gpt-5")
    _prime_copilot(empty_env, "claude-x")
    result = empty_env.run(empty_env.request(waza_mode="copilot-sdk", model=Some("claude-x")))
    assert isinstance(result, Ok), result


@pytest.mark.parametrize("var", ["ANTHROPIC_API_KEY", "OPENAI_API_KEY", "COPILOT_PROVIDER_FOO"])
@pytest.mark.parametrize("mode", ["copilot-sdk", "harness-eval"])
def test_metered_billing_env_is_refused_before_any_launch(
    empty_env: WazaEnv, var: str, mode: str
) -> None:
    _split_env(empty_env)
    _prime_copilot(empty_env, None)
    ambient = {"PATH": empty_env.SAFE_PATH, var: "sk-not-a-real-key"}
    result = empty_env.run(empty_env.request(waza_mode=mode), ambient=ambient)
    assert isinstance(result, Error)
    assert isinstance(result.error, BillingGuardError)
    assert int(result.error.exit_code) == 4
    assert var in result.error.offending_vars
    assert "sk-not-a-real-key" not in repr(result.error)
    assert empty_env.ports.subprocess.requests == []


def test_copilot_sdk_launch_budget_exhaustion_blocks_run(empty_env: WazaEnv) -> None:
    _split_env(empty_env, trials=3)
    _prime_copilot(empty_env, None)
    result = empty_env.run(empty_env.request(waza_mode="copilot-sdk", max_cli_launches=5))
    assert isinstance(result, Error)
    assert isinstance(result.error, BillingGuardError)
    assert result.error.reason_code == "launch_budget_exhausted"
    assert all(req.argv[1] != "run" for req in empty_env.ports.subprocess.requests)


def test_copilot_sdk_pin_tamper_blocks_run(empty_env: WazaEnv) -> None:
    _split_env(empty_env)
    _prime_copilot(empty_env, None)
    result = empty_env.run(empty_env.request(waza_mode="copilot-sdk"), pin=empty_env.pin("f" * 64))
    assert isinstance(result, Error)
    assert isinstance(result.error, IsolationTamperError)
    assert empty_env.ports.subprocess.requests == []


def test_shipped_pin_unpinned_platform_fails_closed(empty_env: WazaEnv) -> None:
    _split_env(empty_env)
    _prime_copilot(empty_env, None)
    params = empty_env.request(waza_mode="copilot-sdk").params
    assert isinstance(params, WazaBenchmarkParams)
    result = run_waza_benchmark(
        empty_env.request(waza_mode="copilot-sdk"),
        params,
        empty_env.deps,
        ambient_env=HashTrieMap({"PATH": empty_env.SAFE_PATH}),
        platform_key=empty_env.PLATFORM,
    )
    assert isinstance(result, Error)
    assert result.error.reason_code == "waza_pin_artifact_missing"


def test_shipped_pin_rejects_mismatched_binary_for_pinned_platform(empty_env: WazaEnv) -> None:
    _split_env(empty_env)
    _prime_copilot(empty_env, None)
    params = empty_env.request(waza_mode="copilot-sdk").params
    assert isinstance(params, WazaBenchmarkParams)
    result = run_waza_benchmark(
        empty_env.request(waza_mode="copilot-sdk"),
        params,
        empty_env.deps,
        ambient_env=HashTrieMap({"PATH": empty_env.SAFE_PATH}),
        platform_key="darwin-arm64",
    )
    assert isinstance(result, Error)
    assert isinstance(result.error, IsolationTamperError)
    assert result.error.reason_code == "pin_sha256_mismatch"
    assert empty_env.ports.subprocess.requests == []


def test_shipped_pin_accepts_matching_pinned_platform_binary(
    empty_env: WazaEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    _split_env(empty_env)
    _prime_copilot(empty_env, None)
    original_sha256 = empty_env.ports.fs.sha256_regular_file
    expected_digest = "8ea238f6d539c23a6116cd59710075f341ffb305c5674c34cb4e7998d3459abd"

    def fake_sha256(path: Path) -> EvalResult[str]:
        if path == empty_env.BINARY:
            return Ok(expected_digest)
        return original_sha256(path)

    monkeypatch.setattr(empty_env.ports.fs, "sha256_regular_file", fake_sha256)
    params = empty_env.request(waza_mode="copilot-sdk").params
    assert isinstance(params, WazaBenchmarkParams)
    result = run_waza_benchmark(
        empty_env.request(waza_mode="copilot-sdk"),
        params,
        empty_env.deps,
        ambient_env=HashTrieMap({"PATH": empty_env.SAFE_PATH}),
        platform_key="darwin-arm64",
    )
    assert isinstance(result, Ok), result
    assert result.ok.cli_launches_used == 2


@pytest.mark.parametrize(
    ("returncode", "outcome", "timed_out", "reason"),
    [
        (1, False, False, "waza_process_failed"),
        (0, False, False, "waza_outcome_missing"),
        (0, True, True, "waza_timeout"),
    ],
)
def test_copilot_sdk_runner_failures(
    empty_env: WazaEnv, returncode: int, outcome: bool, timed_out: bool, reason: str
) -> None:
    _split_env(empty_env)
    _prime_copilot(empty_env, None, returncode=returncode, outcome=outcome)
    if timed_out:
        empty_env.ports.subprocess.results[_run_argv(empty_env, None)] = empty_env.result(
            "", 124, timed_out=True
        )
    result = empty_env.run(empty_env.request(waza_mode="copilot-sdk"))
    assert isinstance(result, Error)
    assert isinstance(result.error, MultiplexerError)
    assert result.error.reason_code == reason


def test_copilot_sdk_nonzero_exit_with_outcome_is_ingested(empty_env: WazaEnv) -> None:
    _split_env(empty_env)
    _prime_copilot(empty_env, None, returncode=1)
    result = empty_env.run(empty_env.request(waza_mode="copilot-sdk"))
    assert isinstance(result, Ok)
    assert result.ok.summary_metrics["waza_returncode"] == 1


def test_copilot_sdk_rejects_invalid_outcome(empty_env: WazaEnv) -> None:
    _split_env(empty_env)
    _prime_copilot(empty_env, None)
    empty_env.ports.fs.files[empty_env.outcome_path()] = b'{"schemaVersion": "2.0", "tasks": []}'
    result = empty_env.run(empty_env.request(waza_mode="copilot-sdk"))
    assert isinstance(result, Error)
    assert result.error.reason_code == "invalid_waza_outcome"


def test_harness_eval_emits_protocol_without_launching(empty_env: WazaEnv) -> None:
    _split_env(empty_env, trials=2, model="default")
    request = empty_env.request(waza_mode="harness-eval", harnesses=("claude", "codex", "claude"))
    result = empty_env.run(request)
    assert isinstance(result, Ok), result
    receipt = result.ok
    assert receipt.plumbing_only is True
    assert receipt.cli_launches_used == 0
    assert receipt.summary_metrics["harness_count"] == 2
    assert receipt.summary_metrics["planned_cli_launches"] == 8
    assert empty_env.ports.subprocess.requests == []
    raw = empty_env.ports.fs.files[empty_env.run_dir.path / HARNESS_PROTOCOL_NAME]
    protocol = json.loads(raw)
    assert protocol["schema_version"] == "harness-eval-protocol/v1"
    assert [arm["arm_id"] for arm in protocol["arms"]] == ["claude-sub", "codex-sub"]
    assert all(
        arm["auth_mode"] == "subscription" and arm["model"] is None for arm in protocol["arms"]
    )
    assert [task["split"] for task in protocol["tasks"]] == ["train", "val"]
    assert b"do a" not in raw


def test_harness_eval_budget_exhaustion_aborts_cleanly(empty_env: WazaEnv) -> None:
    _split_env(empty_env, trials=3)
    request = empty_env.request(
        waza_mode="harness-eval",
        harnesses=("claude", "codex", "agy", "copilot"),
        max_cli_launches=20,
    )
    result = empty_env.run(request)
    assert isinstance(result, Error)
    assert result.error.reason_code == "launch_budget_exhausted"
    assert int(result.error.exit_code) == 4
    assert empty_env.run_dir.path / HARNESS_PROTOCOL_NAME not in empty_env.ports.fs.files


def test_build_copilot_sdk_argv_shape(empty_env: WazaEnv) -> None:
    out = empty_env.outcome_path()
    eval_yaml = empty_env.REPO / empty_env.EVAL_REL
    assert build_copilot_sdk_argv(empty_env.BINARY, eval_yaml, out, NOTHING) == _run_argv(
        empty_env, None
    )
    assert build_copilot_sdk_argv(empty_env.BINARY, eval_yaml, out, Some("m1"))[-2:] == (
        "--model",
        "m1",
    )
