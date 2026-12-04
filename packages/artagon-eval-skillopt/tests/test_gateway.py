"""Offline gateway checks with no provider calls."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from expression import Error, Ok
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import parse_campaign_id
from artagon_eval_core.plugins.contracts import AdapterRuntimeDeps
from artagon_eval_core.ports.fakes import make_fake_runtime_deps
from artagon_eval_core.runtime.latch import CampaignAbortLatch, LaunchBudget
from artagon_eval_core.runtime.redact import SecretVault
from artagon_eval_skillopt.gateway import (
    CLAUDE_REFLECT_ARGS,
    GatewaySession,
    ReflectCall,
    ReflectCommand,
    SubprocessReflectBackend,
    mint_session_token,
    parse_bind,
)
from artagon_eval_skillopt.gateway_http import REFLECT_PATH, serve_request
from artagon_eval_skillopt.harvest import TrajectoryRow, harvest_row
from artagon_eval_skillopt.reflect_policy import enforce_tool_free_output, parse_reflect_request


@dataclass
class RecordingBackend:
    calls: list[ReflectCall] = field(default_factory=list)

    def complete(self, call: ReflectCall) -> EvalResult[str]:
        self.calls.append(call)
        return Ok("response no-display-canary")


def _request(**overrides: object) -> bytes:
    data: dict[str, object] = {"messages": [{"role": "user", "content": "test message"}]}
    data.update(overrides)
    return json.dumps(data).encode()


def test_auth_precedes_reads_and_budget_and_gateway_redacts_both_directions() -> None:
    ports = make_fake_runtime_deps()
    vault = SecretVault(("no-display-canary",), enable_detect_secrets=False)
    deps = AdapterRuntimeDeps(
        ports.subprocess, ports.fs, ports.keyring, ports.custody, ports.clock, vault
    )
    key = deps.custody.mint_campaign_key(parse_campaign_id("skillopt-test"))
    assert isinstance(key, Ok)
    backend = RecordingBackend()
    session = GatewaySession(
        deps, key.ok, backend, LaunchBudget(1), CampaignAbortLatch(), mint_session_token(vault)
    )
    row = harvest_row(
        deps, key.ok, TrajectoryRow(task_id="sample", split="train", text="train row")
    )
    assert isinstance(row, Ok)
    body = _request(
        model="default",
        messages=[{"role": "user", "content": f"no-display-canary\n{row.ok.render()}"}],
    )
    reads: list[int] = []

    def read(length: int) -> bytes:
        reads.append(length)
        return body

    status, _ = serve_request(session, REFLECT_PATH, "Bearer wrong", str(len(body)), read)
    assert status == 401
    assert reads == []
    assert session.budget.remaining == 1
    assert not session.latch.is_tripped
    response = session.handle(f"Bearer {session.token}", body)
    assert isinstance(response, Ok)
    assert response.ok.test_executions == 0
    assert response.ok.verified_trajectories == 1
    assert "no-display-canary" not in response.ok.text
    assert "no-display-canary" not in backend.calls[0].prompt
    assert backend.calls[0].model.is_none()
    exhausted = session.handle(f"Bearer {session.token}", body)
    assert isinstance(exhausted, Error)
    assert exhausted.error.reason_code == "launch_budget_exhausted"
    assert len(backend.calls) == 1


@pytest.mark.parametrize("host", ["0.0.0.0", "localhost", "::1"])  # noqa: S104 - rejected input
def test_bind_requires_exact_ipv4_loopback(host: str) -> None:
    assert isinstance(parse_bind(host, 0), Error)
    assert isinstance(parse_bind("127.0.0.1", 0), Ok)


@pytest.mark.parametrize("sentinel", ["", "Default", " auto "])
def test_model_sentinel_is_absent(sentinel: str) -> None:
    result = parse_reflect_request(_request(model=sentinel, tools=[], tool_choice="none"))
    assert isinstance(result, Ok)
    assert result.ok.model.is_none()


@pytest.mark.parametrize(
    "override",
    [
        {"tools": [{"name": "external"}]},
        {"tool_choice": "auto"},
        {"messages": [{"role": "tool", "content": "output"}]},
        {"messages": [{"role": "assistant", "tool_calls": [{"name": "external"}]}]},
    ],
)
def test_active_tool_fields_fail_closed(override: dict[str, object]) -> None:
    result = parse_reflect_request(_request(**override))
    assert isinstance(result, Error)
    assert result.error.exit_code == 5


def test_recognizes_structured_tool_output() -> None:
    output = '{"message":{"content":[{"type":"tool_use","name":"external"}]}}'
    result = enforce_tool_free_output(output)
    assert isinstance(result, Error)
    assert result.error.exit_code == 5


@pytest.mark.parametrize(
    ("args", "ambient", "code"),
    [
        (("-p",), {}, 5),
        (CLAUDE_REFLECT_ARGS, {"OPENAI_API_KEY": "dummy"}, 4),
    ],
)
def test_subprocess_refuses_unsafe_profile_or_billing_env(
    args: tuple[str, ...], ambient: dict[str, str], code: int
) -> None:
    ports = make_fake_runtime_deps()
    deps = AdapterRuntimeDeps(
        ports.subprocess, ports.fs, ports.keyring, ports.custody, ports.clock, ports.scrubber
    )
    backend = SubprocessReflectBackend(
        deps,
        ReflectCommand(argv=("/fixture/claude", *args)),
        HashTrieMap(ambient),
        Path("/fixture"),
    )
    parsed = parse_reflect_request(_request())
    assert isinstance(parsed, Ok)
    result = backend.complete(ReflectCall(ports.scrubber.scrub("input"), parsed.ok.model))
    assert isinstance(result, Error)
    assert result.error.exit_code == code
    assert ports.subprocess.requests == []
