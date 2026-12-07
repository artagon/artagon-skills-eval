from __future__ import annotations

import json
import platform
from pathlib import Path

import pytest
from expression import Error, Ok, Some
from hypothesis import given, strategies as st
from rpds import HashTrieMap

from artagon_eval_core.domain.primitives import MODEL_SENTINELS
from artagon_eval_core.plugins.contracts import OptimizerRequest
from artagon_eval_core.ports.effects import KeyringProjectionLease, KeyringProjectionSpec
from artagon_eval_core.runtime.latch import CampaignAbortLatch, LaunchBudget
from artagon_eval_core.shell.catalog_loader import load_capability
from artagon_eval_evoskill import solver as solver_module
from artagon_eval_evoskill.solver import CliSolver


def make_solver(opt, deps, *, name="claude", sandbox=False, ambient=None, **extras):
    req = OptimizerRequest.model_validate(
        dict(opt) | {"harness": name, "os_sandbox_active": sandbox} | extras
    )
    latch = CampaignAbortLatch()
    latch.register_termination_hook(deps.subprocess.terminate_active_groups)
    return CliSolver(
        req,
        deps,
        load_capability(name).ok,
        HashTrieMap(
            {
                "CLAUDE_EVAL_OAUTH_TOKEN": "fixture-dedicated",
                "COPILOT_EVAL_GITHUB_TOKEN": "fixture-dedicated",
            }
            if ambient is None
            else ambient
        ),
        LaunchBudget(opt.max_cli_launches),
        latch,
    )


def ws(tmp_path):
    trial = tmp_path / "trial"
    trial.mkdir(mode=0o700)
    return trial


@pytest.mark.parametrize(
    ("name", "frame", "flag"),
    [
        ("claude", {"type": "result", "result": "done"}, "--tools"),
        (
            "codex",
            {"type": "item.completed", "item": {"type": "agent_message", "text": "done"}},
            "--disable",
        ),
        ("agy", {"type": "result", "result": {"response": "done"}}, "--agent"),
        (
            "copilot",
            {"type": "assistant.message", "data": {"content": "done"}},
            "--available-tools",
        ),
    ],
)
def test_dispatch(name, frame, flag, tmp_path, opt, deps, runner, monkeypatch):
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    spec = KeyringProjectionSpec(auth_mode="subscription", harness="agy", require_dbus_proxy=True)
    deps.keyring.leases[spec] = KeyringProjectionLease(
        projected_env=HashTrieMap({"DBUS_SESSION_BUS_ADDRESS": "unix:path=/fixture"}),
        dbus_proxy_pid=Some(123),
    )
    runner.raw = json.dumps(frame)
    solver = make_solver(opt, deps, name=name, sandbox=name == "codex", model=Some("example-model"))
    trial = ws(tmp_path)
    result = solver.solve("one argv; $two", trial, edit=False)
    assert isinstance(result, Ok), result
    assert result.ok == "done"
    job = runner.requests[-1]
    assert flag in job.argv
    assert "example-model" in job.argv
    assert job.argv[-1] == "one argv; $two"
    if name == "agy":
        profile = Path(job.env["HOME"]) / ".gemini/config/agents/evo-text/agent.md"
        assert "tools: []" in profile.read_text()


def test_latched_error_scrubs_stderr_and_prevents_next_launch(opt, deps, runner, tmp_path):
    solver = make_solver(opt, deps)
    runner.exit_code = 1
    runner.stderr = "diagnostic fixture-dedicated"
    trial = ws(tmp_path)
    outcome = solver.solve("first", trial, edit=False)
    assert "fixture-dedicated" not in str(outcome.error)
    assert "diagnostic" in outcome.error.message
    assert solver.latch.is_tripped
    assert solver.solve("next", trial, edit=False).error == outcome.error
    assert len(runner.requests) == 1


def test_successful_stdout_scrub(opt, deps, runner, tmp_path):
    runner.raw = json.dumps({"type": "result", "result": "reply fixture-dedicated"})
    result = make_solver(opt, deps).solve("task", ws(tmp_path), edit=False)
    assert isinstance(result, Ok)
    assert result.ok.startswith("reply ")
    assert "fixture-dedicated" not in result.ok


def test_sandboxed_solver_withholds_ambient_oauth_tokens(opt, deps, runner, tmp_path, monkeypatch):
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    runner.raw = json.dumps({"type": "result", "result": "done"})
    ambient = HashTrieMap(
        {
            "CLAUDE_CODE_OAUTH_TOKEN": "ambient-claude-canary",
            "COPILOT_GITHUB_TOKEN": "ambient-copilot-canary",
            "CLAUDE_EVAL_OAUTH_TOKEN": "dedicated-canary",
            "COPILOT_EVAL_GITHUB_TOKEN": "dedicated-canary",
        }
    )
    result = make_solver(opt, deps, sandbox=True, ambient=ambient).solve(
        "task", ws(tmp_path), edit=False
    )
    assert isinstance(result, Ok)
    child_env = runner.requests[-1].env
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in child_env
    assert "COPILOT_GITHUB_TOKEN" not in child_env
    assert "CLAUDE_EVAL_OAUTH_TOKEN" not in child_env
    assert "COPILOT_EVAL_GITHUB_TOKEN" not in child_env


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        ('{"error":{"code":429,"message":"rate limit reached"}}', 7),
        (
            '{"type":"assistant","message":{"content":[{"type":"tool_use","id":"x","name":"Read"}]}}',
            5,
        ),
    ],
)
def test_fatal_frames(raw, code, opt, deps, runner, tmp_path):
    runner.raw = raw
    s = make_solver(opt, deps)
    outcome = s.solve("task", ws(tmp_path), edit=False)
    assert isinstance(outcome, Error)
    assert outcome.error.exit_code == code
    assert s.latch.is_tripped


def test_no_implicit_auth_or_unvalidated_codex_profile(opt, deps, runner, tmp_path):
    trial = ws(tmp_path)
    assert make_solver(opt, deps, ambient={}).solve("first", trial, edit=False).error.exit_code == 3
    assert (
        make_solver(opt, deps, name="codex").solve("first", trial, edit=False).error.exit_code == 5
    )
    assert runner.requests == []


@pytest.mark.property
@given(st.sampled_from(tuple(sorted(MODEL_SENTINELS))), st.booleans())
def test_model_sentinels_normalize_before_flag_building(sentinel, upper):
    raw = sentinel.upper() if upper else sentinel
    assert solver_module.model_arguments(raw, "--model").ok == ()
