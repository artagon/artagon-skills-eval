"""Deterministic ntm/herdr/cao/hcom driver tests over fake ports (no tmux, no network)."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from expression import Error, Ok, Some
from hypothesis import given, strategies as st
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import (
    EvalResult,
    IsolationTamperError,
    MultiplexerError,
    map_error_to_exit_code,
)
from artagon_eval_core.domain.primitives import static_redacted_literal
from artagon_eval_core.ports.effects import SubprocessRequest, SubprocessResult
from artagon_eval_core.ports.fakes import FakeSecretScrubberPort, FakeSubprocessPort
from artagon_eval_core.ports.filesystem import FakeFilesystemPort
from artagon_eval_core.runtime.redact import SecretVault
from artagon_eval_core.shell.multiplexers.cao import cao_session_name, run_cao_trial
from artagon_eval_core.shell.multiplexers.cao_support import (
    CaoHttpResponse,
    CaoPorts,
    CaoServerHandle,
    HttpMethod,
    verify_loopback_origin,
)
from artagon_eval_core.shell.multiplexers.common import (
    BASE_ENV_KEYS,
    FAILED_STATES,
    NON_SECRET_SESSION_ENV_KEYS,
    SETTLED_STATES,
    MultiplexerPorts,
    MultiplexerRunRequest,
    PollState,
    advance_settle,
    build_env,
    multiplexer_error,
    poll_until_settled,
    session_label,
)
from artagon_eval_core.shell.multiplexers.hcom import (
    HcomTrialRequest,
    configured_harnesses,
    requires_hcom_coordination,
    run_hcom_trial,
    verify_hcom_operator_hooks,
)
from artagon_eval_core.shell.multiplexers.herdr import run_herdr_trial
from artagon_eval_core.shell.multiplexers.ntm import run_ntm_trial
from artagon_eval_core.shell.multiplexers.tmux import tmux_socket_name

TRIAL = Path("/eval/runs/trial-1")
WORKSPACE = Path("/eval/ws/proj")
DESCRIPTOR = TRIAL / "descriptor.json"
SHIM = Path("/eval/bin/art-shim")
CANARY = "hunter2-super-secret-value-0001"
NTM_BIN = "/opt/ntm/bin/ntm"

type Responder = Callable[[tuple[str, ...]], SubprocessResult | None]


class ScriptedSubprocess(FakeSubprocessPort):
    """Fake subprocess port answering by argv pattern; unscripted argv still fails closed."""

    def __init__(self, respond: Responder) -> None:
        super().__init__()
        self.respond = respond

    def run(self, request: SubprocessRequest) -> EvalResult[SubprocessResult]:
        result = self.respond(request.argv)
        if result is None:
            return super().run(request)
        self.requests.append(request)
        return Ok(result)


def _res(stdout: str = "", *, returncode: int = 0, timed_out: bool = False) -> SubprocessResult:
    return SubprocessResult(
        returncode=returncode, stdout=stdout, stderr="", timed_out=timed_out, duration_ms=1.0
    )


def _request(**overrides: object) -> MultiplexerRunRequest:
    fields: dict[str, object] = {
        "harness": "claude",
        "trial_root": TRIAL,
        "workspace_dir": WORKSPACE,
        "descriptor_path": DESCRIPTOR,
        "shim_path": SHIM,
        "prompt": "Fix the failing test.",
        "spawn_env": HashTrieMap(
            {"PATH": "/usr/bin:/bin", "ANTHROPIC_API_KEY": CANARY, "CLAUDE_CONFIG_DIR": "/c"}
        ),
        "timeout_seconds": 1.0,
        "poll_interval_seconds": 0.25,
    }
    return MultiplexerRunRequest.model_validate({**fields, **overrides})


@dataclass
class Harness:
    subprocess: ScriptedSubprocess
    fs: FakeFilesystemPort = field(default_factory=FakeFilesystemPort)
    vault: SecretVault = field(default_factory=lambda: SecretVault((CANARY,)))
    sleeps: list[float] = field(default_factory=list[float])

    @property
    def ports(self) -> MultiplexerPorts:
        return MultiplexerPorts(self.subprocess, self.fs, self.vault, self.sleeps.append)

    def argvs(self, *prefix: str) -> list[tuple[str, ...]]:
        return [r.argv for r in self.subprocess.requests if r.argv[: len(prefix)] == prefix]


def _ok[T](result: EvalResult[T]) -> T:
    match result:
        case Ok(value):
            return value
        case Error(err):
            pytest.fail(f"unexpected error: {err!r}")


def _err[T](result: EvalResult[T]) -> MultiplexerError:
    match result:
        case Error(MultiplexerError() as err):
            assert map_error_to_exit_code(err) == 8
            assert int(err.exit_code) == 8
            return err
        case _:
            pytest.fail(f"expected MultiplexerError, got {result!r}")


def _no_secret_anywhere(h: Harness) -> None:
    for request in h.subprocess.requests:
        assert "ANTHROPIC_API_KEY" not in request.env
        assert all(CANARY not in arg for arg in request.argv)


# --------------------------------------------------------------------------- NTM


def _ntm(statuses: list[str], *, fail: str | None = None, output: str = "") -> ScriptedSubprocess:
    states: Iterator[str] = iter(statuses)

    def respond(argv: tuple[str, ...]) -> SubprocessResult | None:
        if argv[0] == "tmux":
            return _res(returncode=1)  # no server left: still a clean teardown
        command = argv[3]
        if command == fail:
            return _res("boom", returncode=1)
        if command == "status":
            return _res(json.dumps({"state": next(states, statuses[-1]), "output": output}))
        return _res()

    return ScriptedSubprocess(respond)


def test_ntm_happy_path_isolates_tmux_and_redacts_output() -> None:
    h = Harness(_ntm(["busy", "idle", "idle"], output=f"done {CANARY}"))
    receipt = _ok(run_ntm_trial(_request(), h.ports, ntm_bin=NTM_BIN))
    assert receipt.status == "completed"
    assert receipt.polls == 3
    assert receipt.teardown_ok
    assert receipt.socket_name == Some(tmux_socket_name(TRIAL))
    assert CANARY not in receipt.model_dump_json()
    assert h.sleeps == [0.25, 0.25]
    (spawn,) = h.argvs(NTM_BIN, "--config", str(TRIAL / "ntm" / "config.toml"), "spawn")
    label = session_label(_request())
    assert ("--label", label) == spawn[5:7]
    assert {"--no-user", "--safety", "--no-recovery", "--no-cass-context", "--cc=1"} <= set(spawn)
    assert f"ARTHARNESS_DESCRIPTOR={DESCRIPTOR}" in spawn
    assert len(h.argvs(NTM_BIN, "--config", str(TRIAL / "ntm" / "config.toml"), "kill")) == 1
    kills = h.argvs("tmux", "-L")
    assert kills == [
        ("tmux", "-L", tmux_socket_name(TRIAL), "kill-server"),
        ("tmux", "-L", "default", "kill-server"),
    ]
    tmux_env = next(r.env for r in h.subprocess.requests if r.argv[0] == "tmux")
    assert tmux_env["TMUX_TMPDIR"] == str(TRIAL / "tmux")
    config = h.fs.files[TRIAL / "ntm" / "config.toml"].decode()
    assert "[agent_mail]\nenabled = false" in config
    assert "[spawn_pacing]\nenabled = false" in config
    assert TRIAL / "tmux.conf" in h.fs.files
    assert TRIAL / "tmux" in h.fs.directories
    _no_secret_anywhere(h)


def test_ntm_timeout_is_bounded_and_reported() -> None:
    h = Harness(_ntm(["busy"]))
    receipt = _ok(run_ntm_trial(_request(), h.ports, ntm_bin=NTM_BIN))
    assert receipt.status == "timeout"
    assert receipt.polls == 4
    assert len(h.sleeps) == 4


def test_ntm_failed_state_settles_as_failed() -> None:
    receipt = _ok(run_ntm_trial(_request(), Harness(_ntm(["ERROR "])).ports, ntm_bin=NTM_BIN))
    assert receipt.status == "failed"


def test_ntm_spawn_failure_maps_to_exit_8_and_still_kills_tmux() -> None:
    h = Harness(_ntm(["idle"], fail="spawn"))
    err = _err(run_ntm_trial(_request(), h.ports, ntm_bin=NTM_BIN))
    assert err.reason_code == "ntm_command_failed"
    assert len(h.argvs("tmux", "-L")) == 2


def test_ntm_status_never_succeeding_is_status_failed() -> None:
    err = _err(
        run_ntm_trial(_request(), Harness(_ntm(["idle"], fail="status")).ports, ntm_bin=NTM_BIN)
    )
    assert err.reason_code == "ntm_status_failed"


@pytest.mark.parametrize("delay", [0, 300_001])
def test_ntm_rejects_out_of_range_delay(delay: int) -> None:
    h = Harness(_ntm(["idle"]))
    err = _err(run_ntm_trial(_request(), h.ports, ntm_bin=NTM_BIN, pane_init_delay_ms=delay))
    assert err.reason_code == "ntm_bad_delay"
    assert h.subprocess.requests == []


def test_ntm_missing_binary_is_binary_missing() -> None:
    err = _err(run_ntm_trial(_request(), Harness(_ntm(["idle"])).ports))
    assert err.reason_code == "ntm_binary_missing"


def test_ntm_send_timeout_maps_to_command_timeout() -> None:
    def respond(argv: tuple[str, ...]) -> SubprocessResult | None:
        return _res(timed_out=True) if argv[3:4] == ("send",) else _res()

    err = _err(
        run_ntm_trial(_request(), Harness(ScriptedSubprocess(respond)).ports, ntm_bin=NTM_BIN)
    )
    assert err.reason_code == "ntm_command_timeout"


def test_ntm_large_prompt_is_spilled_to_private_file() -> None:
    h = Harness(_ntm(["completed"]))
    big = "x" * 13_000
    _ = _ok(run_ntm_trial(_request(prompt=big), h.ports, ntm_bin=NTM_BIN))
    assert h.fs.files[TRIAL / "ntm" / "task-prompt.md"] == big.encode()
    (send,) = [a for a in h.subprocess.requests if a.argv[3:4] == ("send",)]
    assert send.argv[-1].startswith("Read the full task specification from")


# ------------------------------------------------------------------------- HERDR


def _herdr(
    statuses: list[str], *, create: object | None = None, fail: str = ""
) -> ScriptedSubprocess:
    states: Iterator[str] = iter(statuses)
    created = (
        create
        if create is not None
        else {"result": {"workspace": {"workspace_id": "ws-1"}, "root_pane": {"pane_id": "p-1"}}}
    )

    def respond(argv: tuple[str, ...]) -> SubprocessResult | None:
        verb = " ".join(argv[1:3])
        if verb == fail:
            return _res("no", returncode=2)
        if verb == "agent get":
            return _res(json.dumps({"result": {"agent": {"status": next(states, statuses[-1])}}}))
        bodies: Mapping[str, object] = {
            "workspace create": created,
            "agent start": {"result": {"agent_id": "a-1"}},
            "pane read-text": {"result": {"text": f"final {CANARY}"}},
        }
        return _res(json.dumps(bodies.get(verb, {"result": {}})))

    return ScriptedSubprocess(respond)


def test_herdr_happy_path_closes_workspace_and_isolates_env() -> None:
    h = Harness(_herdr(["working", "idle", "idle"]))
    receipt = _ok(run_herdr_trial(_request(), h.ports, herdr_bin="/opt/herdr"))
    assert receipt.session_name == "ws-1"
    assert receipt.status == "completed"
    assert receipt.teardown_ok
    assert CANARY not in receipt.model_dump_json()
    (create,) = h.argvs("/opt/herdr", "workspace", "create")
    assert create[3:5] == ("--name", session_label(_request()))
    assert f"ZDOTDIR={TRIAL / 'pane-home'}" in create
    assert f"HOME={TRIAL / 'home'}" in create
    assert h.argvs("/opt/herdr", "workspace", "close") == [
        ("/opt/herdr", "workspace", "close", "ws-1", "--json")
    ]
    assert b"unsetopt GLOBAL_RCS" in h.fs.files[TRIAL / "pane-home" / ".zshenv"]
    _no_secret_anywhere(h)


def test_herdr_missing_ids_fails_without_close() -> None:
    h = Harness(_herdr(["idle"], create={"result": {}}))
    err = _err(run_herdr_trial(_request(), h.ports, herdr_bin="/opt/herdr"))
    assert err.reason_code == "herdr_missing_ids"
    assert h.argvs("/opt/herdr", "workspace", "close") == []


def test_herdr_agent_failure_still_closes_workspace() -> None:
    h = Harness(_herdr(["idle"], fail="agent start"))
    err = _err(run_herdr_trial(_request(), h.ports, herdr_bin="/opt/herdr"))
    assert err.reason_code == "herdr_command_failed"
    assert len(h.argvs("/opt/herdr", "workspace", "close")) == 1


# --------------------------------------------------------------------------- CAO


@dataclass
class FakeCaoServer:
    fail: bool = False
    started: list[tuple[str, ...]] = field(default_factory=list[tuple[str, ...]])
    envs: list[HashTrieMap[str, str]] = field(default_factory=list)
    stopped: int = 0

    def start(
        self, argv: tuple[str, ...], *, env: HashTrieMap[str, str], cwd: Path, log_path: Path
    ) -> EvalResult[CaoServerHandle]:
        del cwd, log_path
        self.started.append(argv)
        self.envs.append(env)
        if self.fail:
            return Error(
                IsolationTamperError(
                    reason_code="spawn", message=static_redacted_literal("spawn failed")
                )
            )
        return Ok(CaoServerHandle(pid=4242, origin="http://127.0.0.1:45678"))

    def stop(self, handle: CaoServerHandle) -> bool:
        del handle
        self.stopped += 1
        return True


@dataclass
class FakeCaoHttp:
    statuses: list[str]
    token_echo: str = ""
    create_status: int = 201
    calls: list[tuple[HttpMethod, str]] = field(default_factory=list[tuple[HttpMethod, str]])
    tokens: set[str] = field(default_factory=set[str])

    def request(
        self,
        method: HttpMethod,
        url: str,
        *,
        token: str,
        body: Mapping[str, object] | None,
        timeout: float,
    ) -> EvalResult[CaoHttpResponse]:
        del body, timeout
        self.calls.append((method, url))
        self.tokens.add(token)
        path = urlsplit(url).path
        response: object = {}
        status = 200
        if path == "/health":
            response = {"status": "ok"}
        elif method == "POST" and path == "/sessions":
            status, response = self.create_status, {"terminal_id": "term-1"}
        elif path == "/terminals/term-1":
            response = {
                "status": self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
            }
        elif path == "/terminals/term-1/output":
            response = {"output": f"answer {self.token_echo}"}
        return Ok(CaoHttpResponse(status, response))


def _cao_ports(http: FakeCaoHttp, server: FakeCaoServer, port: int = 45678) -> CaoPorts:
    return CaoPorts(
        server=server, http=http, allocate_port=lambda: port, mint_token=lambda: "tok-" + "z" * 24
    )


def _tmux_only() -> ScriptedSubprocess:
    return ScriptedSubprocess(lambda argv: _res() if argv[0] == "tmux" else None)


def test_cao_happy_path_uses_private_loopback_server_and_tears_down() -> None:
    token = "tok-" + "z" * 24
    http, server = FakeCaoHttp(["processing", "completed"], token_echo=token), FakeCaoServer()
    h = Harness(_tmux_only())
    receipt = _ok(
        run_cao_trial(
            _request(), h.ports, _cao_ports(http, server), cao_server_bin="/opt/cao-server"
        )
    )
    assert receipt.status == "completed"
    assert receipt.teardown_ok
    assert receipt.session_name == cao_session_name(_request())
    assert token not in receipt.model_dump_json()
    (argv,) = server.started
    assert argv == (
        "/opt/cao-server",
        "--host",
        "127.0.0.1",
        "--port",
        "45678",
        "--terminal",
        "tmux",
        "--agents-dir",
        str(TRIAL / "cao" / "agents"),
    )
    assert "ANTHROPIC_API_KEY" not in server.envs[0]
    assert server.envs[0]["TMUX_TMPDIR"] == str(TRIAL / "tmux")
    assert server.stopped == 1
    assert ("DELETE", f"http://127.0.0.1:45678/sessions/{receipt.session_name}") in http.calls
    assert all(url.startswith("http://127.0.0.1:45678/") for _, url in http.calls)
    profile = h.fs.files[TRIAL / "cao" / "agents" / "claude_eval.md"].decode()
    assert 'provider: "claude_code"' in profile
    assert len(h.argvs("tmux", "-L")) == 2


def test_cao_refuses_operator_port_before_launch() -> None:
    server = FakeCaoServer()
    err = _err(
        run_cao_trial(
            _request(),
            Harness(_tmux_only()).ports,
            _cao_ports(FakeCaoHttp(["idle"]), server, 9889),
            cao_server_bin="/opt/cao-server",
        )
    )
    assert err.reason_code == "cao_operator_port_forbidden"
    assert server.started == []


def test_cao_session_create_failure_stops_server_and_keeps_token_out() -> None:
    server, http = FakeCaoServer(), FakeCaoHttp(["idle"], create_status=500)
    err = _err(
        run_cao_trial(
            _request(),
            Harness(_tmux_only()).ports,
            _cao_ports(http, server),
            cao_server_bin="/opt/cao-server",
        )
    )
    assert err.reason_code == "cao_session_create_failed"
    assert server.stopped == 1
    assert "zzzz" not in err.model_dump_json()


def test_cao_server_start_failure_maps_to_exit_8() -> None:
    err = _err(
        run_cao_trial(
            _request(),
            Harness(_tmux_only()).ports,
            _cao_ports(FakeCaoHttp(["idle"]), FakeCaoServer(fail=True)),
            cao_server_bin="/opt/cao-server",
        )
    )
    assert err.reason_code == "cao_server_exec_failed"


@pytest.mark.parametrize(
    ("origin", "reason"),
    [
        ("http://localhost:4000", "cao_non_loopback_origin"),
        ("https://127.0.0.1:4000", "cao_non_loopback_origin"),
        ("http://10.0.0.1:4000", "cao_non_loopback_origin"),
        ("http://127.0.0.1:80", "cao_bad_origin"),
        ("http://127.0.0.1:9889", "cao_operator_port_forbidden"),
    ],
)
def test_verify_loopback_origin_rejections(origin: str, reason: str) -> None:
    assert _err(verify_loopback_origin(origin, FakeSecretScrubberPort())).reason_code == reason


# -------------------------------------------------------------------------- HCOM

PROJECT = Path("/eval/project")


def _hcom_request(**overrides: object) -> HcomTrialRequest:
    fields: dict[str, object] = {
        "argv": ("claude", "-p", "go"),
        "cwd": WORKSPACE,
        "project_root": PROJECT,
        "multi_agent": True,
        "required_harnesses": ("claude", "codex"),
    }
    return HcomTrialRequest.model_validate({**fields, **overrides})


def _hcom_harness(status: object, *, profile: bool = True) -> Harness:
    def respond(argv: tuple[str, ...]) -> SubprocessResult | None:
        if argv[-2:] == ("status", "--json"):
            return _res(status if isinstance(status, str) else json.dumps(status))
        return _res("trial ok") if argv[0] == "claude" else None

    h = Harness(ScriptedSubprocess(respond))
    h.subprocess.executables["hcom"] = Path("/opt/hcom/hcom")
    if profile:
        h.fs.files[PROJECT / ".hcom" / "config.toml"] = b"[hcom]\n"
    return h


def test_hcom_single_agent_runs_directly_without_gate() -> None:
    h = _hcom_harness({}, profile=False)
    receipt = _ok(run_hcom_trial(_hcom_request(multi_agent=False), h.ports))
    assert receipt.session_name == "single_agent"
    assert receipt.status == "completed"
    assert receipt.exit_code == Some(0)
    assert [r.argv for r in h.subprocess.requests] == [("claude", "-p", "go")]


def test_hcom_multi_agent_requires_operator_profile() -> None:
    h = _hcom_harness({"hooks": {"claude": True, "codex": True}}, profile=False)
    assert _err(run_hcom_trial(_hcom_request(), h.ports)).reason_code == "hcom_profile_unconfigured"
    assert h.subprocess.requests == []


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        ("not json", "hcom_status_invalid_json"),
        ({"ok": False}, "hcom_hooks_unconfigured"),
        ({"hooks": {"claude": "installed", "codex": False}}, "hcom_hooks_unconfigured"),
    ],
)
def test_hcom_gate_rejections(status: object, reason: str) -> None:
    h = _hcom_harness(status)
    assert _err(run_hcom_trial(_hcom_request(), h.ports)).reason_code == reason
    assert all(r.argv[0] != "claude" for r in h.subprocess.requests)


def test_hcom_multi_agent_copies_profile_into_trial_and_runs() -> None:
    h = _hcom_harness(
        {"hooks": {"claude": "installed"}, "clients": [{"name": "codex", "enabled": True}]}
    )
    receipt = _ok(run_hcom_trial(_hcom_request(trial_root=Some(TRIAL)), h.ports))
    assert receipt.session_name == "hcom_multi_agent"
    assert h.fs.files[TRIAL / ".hcom" / "config.toml"] == b"[hcom]\n"
    trial_run = next(r for r in h.subprocess.requests if r.argv[0] == "claude")
    assert trial_run.env["HCOM_DIR"] == str(TRIAL / ".hcom")
    probe = next(r for r in h.subprocess.requests if r.argv[-1] == "--json")
    assert probe.argv == ("/opt/hcom/hcom", "status", "--json")
    assert probe.env["HCOM_PROJECT_ROOT"] == str(PROJECT)


def test_hcom_prefers_project_coordinator_script() -> None:
    h = _hcom_harness({"hooks": {"claude": True, "codex": True}})
    script = PROJECT / "scripts" / "hcom-coordinator.sh"
    h.fs.files[script] = b"#!/usr/bin/env bash\n"
    _ = _ok(verify_hcom_operator_hooks(h.ports, _hcom_request()))
    assert h.subprocess.requests[0].argv == ("bash", str(script), "status", "--json")


def test_configured_harnesses_accepts_map_and_list_forms() -> None:
    status = json.loads(
        '{"hooks": {"claude": "Active", "copilot": "missing"},'
        ' "integrations": ["agy", {"name": "codex", "installed": false}, {"client": "x"}]}'
    )
    assert configured_harnesses(status) == frozenset({"claude", "agy", "x"})


def test_requires_hcom_coordination_switches() -> None:
    assert not requires_hcom_coordination()
    assert requires_hcom_coordination(" HCOM ")
    assert requires_hcom_coordination(hcom_enabled=True)
    assert requires_hcom_coordination(multi_agent=True)


# -------------------------------------------------------------------- properties

_case_noise = st.sampled_from([str.upper, str.lower, str.title, lambda s: f"  {s}\t"])


@pytest.mark.property
@given(
    state=st.sampled_from(sorted(SETTLED_STATES)),
    noise=_case_noise,
    saw=st.booleans(),
    idle=st.integers(0, 5),
)
def test_property_settled_states_always_settle(
    state: str, noise: Callable[[str], str], saw: bool, idle: int
) -> None:
    verdict, _, _ = advance_settle(noise(state), saw, idle)
    assert verdict == ("failed" if state in FAILED_STATES else "completed")


@pytest.mark.property
@given(
    statuses=st.lists(st.sampled_from(["busy", "idle", "ready", "weird", "running"]), max_size=20)
)
def test_property_idle_needs_prior_activity_and_two_idles(statuses: list[str]) -> None:
    saw, idle = False, 0
    for status in statuses:
        verdict, saw, idle = advance_settle(status, saw, idle)
        if verdict is not None:
            assert saw
            assert idle >= 2
            break


@pytest.mark.property
@given(
    timeout=st.floats(min_value=0.01, max_value=5.0),
    interval=st.floats(min_value=0.01, max_value=1.0),
)
def test_property_polling_is_bounded_without_wall_clock(timeout: float, interval: float) -> None:
    sleeps: list[float] = []
    polls: list[int] = []
    ports = MultiplexerPorts(
        FakeSubprocessPort(), FakeFilesystemPort(), FakeSecretScrubberPort(), sleeps.append
    )
    request = _request(timeout_seconds=timeout, poll_interval_seconds=interval)

    def poll() -> EvalResult[PollState]:
        polls.append(1)
        return Ok(PollState("busy", ""))

    outcome = _ok(poll_until_settled(ports, request, poll))
    bound = max(1, int(timeout / interval))
    assert outcome.status == "timeout"
    assert len(polls) == bound == outcome.polls
    assert len(sleeps) == bound


@pytest.mark.property
@given(
    reason=st.from_regex(r"[a-z]{2,8}_[a-z_]{2,20}", fullmatch=True),
    prefix=st.text(max_size=40),
)
def test_property_every_multiplexer_error_is_exit_8_and_redacted(reason: str, prefix: str) -> None:
    vault = SecretVault((CANARY,), enable_detect_secrets=False)
    err = _err(multiplexer_error(reason, vault, f"{prefix}{CANARY}"))
    assert err.reason_code == reason
    assert CANARY not in err.model_dump_json()


@pytest.mark.property
@given(
    env=st.dictionaries(
        st.from_regex(r"[A-Z][A-Z_]{0,15}", fullmatch=True), st.text(max_size=20), max_size=12
    )
)
def test_property_build_env_is_allowlisted(env: dict[str, str]) -> None:
    request = _request(spawn_env=HashTrieMap(env))
    built = build_env(request, {"PATH": "/shim:/usr/bin"})
    allowed = {*BASE_ENV_KEYS, *NON_SECRET_SESSION_ENV_KEYS, "HOME", "ARTHARNESS_DESCRIPTOR"}
    assert set(built.keys()) <= allowed
    assert built["HOME"] == str(TRIAL / "home")
    assert built["ARTHARNESS_DESCRIPTOR"] == str(DESCRIPTOR)
