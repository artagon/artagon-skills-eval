"""Ephemeral CAO driver: private cao-server on a loopback port, session/terminal lifecycle."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import quote, urlencode

from expression import Error, Ok
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.shell.multiplexers.cao_support import (
    EVAL_CAO_PROFILES,
    MAX_CAO_INPUT_QUERY_BYTES,
    CaoHttpResponse,
    CaoPorts,
    CaoServerHandle,
    HttpMethod,
    body_str,
    render_eval_profile,
    status_text,
    verify_loopback_origin,
)
from artagon_eval_core.shell.multiplexers.common import (
    MultiplexerPorts,
    MultiplexerRunReceipt,
    MultiplexerRunRequest,
    PollState,
    SettleOutcome,
    build_env,
    multiplexer_error,
    non_secret_pairs,
    poll_until_settled,
    receipt,
    resolve_executable,
    short_digest,
)
from artagon_eval_core.shell.multiplexers.tmux import (
    TmuxIsolation,
    kill_isolated_tmux,
    stage_isolated_tmux,
)

_CAO_DIRS = ("agents", "config", "data", "state", "cache")


@dataclass(frozen=True, slots=True)
class _CaoRun:
    ports: MultiplexerPorts
    cao: CaoPorts
    request: MultiplexerRunRequest
    origin: str
    token: str
    session: str
    tmux: TmuxIsolation


def cao_session_name(request: MultiplexerRunRequest) -> str:
    return f"eval-{request.harness}-{short_digest(str(request.descriptor_path), 10)}"


def _http(
    run: _CaoRun,
    method: HttpMethod,
    path: str,
    *,
    ok: frozenset[int],
    reason: str,
    body: Mapping[str, object] | None = None,
    timeout: float = 5.0,
) -> EvalResult[CaoHttpResponse]:
    url = f"{run.origin}{path}"
    match run.cao.http.request(method, url, token=run.token, body=body, timeout=timeout):
        case Ok(resp) if resp.status in ok:
            return Ok(resp)
        case Ok(resp):
            return multiplexer_error(reason, run.ports.scrubber, f"HTTP {resp.status}")
        case Error(_):
            return multiplexer_error("cao_http_unreachable", run.ports.scrubber)


def _stage(ports: MultiplexerPorts, request: MultiplexerRunRequest) -> EvalResult[None]:
    cao_dir = request.trial_root / "cao"
    for directory in (cao_dir, *(cao_dir / name for name in _CAO_DIRS)):
        match ports.fs.create_private_dir_0700(directory):
            case Error(err):
                return Error(err)
            case Ok(_):
                pass
    name, text = render_eval_profile(request.harness, request.model.default_value(None))
    return ports.fs.atomic_write_0600(cao_dir / "agents" / name, text.encode("utf-8"))


def _server_env(
    request: MultiplexerRunRequest, tmux: TmuxIsolation, token: str
) -> HashTrieMap[str, str]:
    cao_dir = request.trial_root / "cao"
    base_path = request.spawn_env.get("PATH", "/usr/bin:/bin")
    return build_env(
        request,
        {
            "PATH": f"{request.shim_path.parent}:{base_path}",
            **tmux.env(),
            **{
                f"XDG_{n.upper()}_HOME": str(cao_dir / n)
                for n in ("config", "data", "state", "cache")
            },
            "CAO_DB_PATH": str(cao_dir / "data" / "cao.db"),
            "CAO_AUTH_LOCAL_TOKEN": token,
        },
    )


def _health(run: _CaoRun) -> EvalResult[None]:
    attempts = max(
        1, int(min(20.0, run.request.timeout_seconds) / run.request.poll_interval_seconds)
    )
    for _ in range(attempts):
        match run.cao.http.request(
            "GET", f"{run.origin}/health", token=run.token, body=None, timeout=2.0
        ):
            case Ok(resp) if resp.status == 200 and status_text(resp.body) in (
                "ok",
                "healthy",
                "unknown",
            ):
                return Ok(None)
            case _:
                run.ports.sleep(run.request.poll_interval_seconds)
    return multiplexer_error("cao_health_timeout", run.ports.scrubber)


def _create_session(run: _CaoRun) -> EvalResult[str]:
    profile, provider = EVAL_CAO_PROFILES[run.request.harness]
    query = urlencode(
        {
            "agent_profile": profile,
            "provider": provider,
            "working_directory": str(run.request.workspace_dir),
            "session_name": run.session,
            "idempotency_key": f"idem-{short_digest(run.session, 10)}",
        }
    )
    env_vars = dict(non_secret_pairs(run.request))
    created = _http(
        run,
        "POST",
        f"/sessions?{query}",
        ok=frozenset({200, 201}),
        reason="cao_session_create_failed",
        body={"env_vars": env_vars},
        timeout=min(60.0, run.request.timeout_seconds),
    )
    return created.bind(
        lambda resp: (
            Ok(tid)
            if (tid := body_str(resp.body, "terminal_id", "terminal", "id"))
            else multiplexer_error("cao_missing_terminal_id", run.ports.scrubber)
        )
    )


def _prompt(run: _CaoRun) -> EvalResult[str]:
    prompt = run.request.prompt
    if len(quote(prompt, safe="")) <= MAX_CAO_INPUT_QUERY_BYTES:
        return Ok(prompt)
    path = run.request.trial_root / "cao" / "task-prompt.md"
    pointer = (
        f"Read the full task specification from {path} and complete it in "
        f"{run.request.workspace_dir}."
    )
    return run.ports.fs.atomic_write_0600(path, prompt.encode("utf-8")).map(lambda _n: pointer)


def _drive_terminal(run: _CaoRun, terminal: str) -> EvalResult[SettleOutcome]:
    def poll() -> EvalResult[PollState]:
        return _http(
            run,
            "GET",
            f"/terminals/{terminal}",
            ok=frozenset({200}),
            reason="cao_terminal_status_failed",
        ).map(lambda resp: PollState(status_text(resp.body), ""))

    def capture(outcome: SettleOutcome) -> EvalResult[SettleOutcome]:
        return _http(
            run,
            "GET",
            f"/terminals/{terminal}/output",
            ok=frozenset({200}),
            reason="cao_terminal_output_failed",
        ).map(
            lambda resp: SettleOutcome(
                outcome.status, body_str(resp.body, "output", "content") or "", outcome.polls
            )
        )

    sent = _prompt(run).bind(
        lambda text: _http(
            run,
            "POST",
            f"/terminals/{terminal}/input?{urlencode({'message': text})}",
            ok=frozenset({200, 201, 202, 204}),
            reason="cao_terminal_input_failed",
            body={},
            timeout=15.0,
        )
    )
    return sent.bind(lambda _r: poll_until_settled(run.ports, run.request, poll)).bind(capture)


def _with_server(run: _CaoRun, handle: CaoServerHandle) -> EvalResult[MultiplexerRunReceipt]:
    session = _health(run).bind(lambda _n: _create_session(run))
    outcome = session.bind(lambda terminal: _drive_terminal(run, terminal))
    deleted = (
        session.is_error()
        or _http(
            run,
            "DELETE",
            f"/sessions/{run.session}",
            ok=frozenset({200, 202, 204}),
            reason="cao_session_delete_failed",
        ).is_ok()
    )
    stopped = run.cao.server.stop(handle)
    tmux_ok = kill_isolated_tmux(run.ports, run.tmux, run.request.workspace_dir)
    return outcome.map(
        lambda done: receipt(
            run.ports,
            "cao",
            run.session,
            done,
            teardown_ok=deleted and stopped and tmux_ok,
            socket_name=run.tmux.socket_name,
        )
    )


def run_cao_trial(
    request: MultiplexerRunRequest,
    ports: MultiplexerPorts,
    cao: CaoPorts,
    *,
    cao_server_bin: str = "cao-server",
    tmux_bin: str = "tmux",
) -> EvalResult[MultiplexerRunReceipt]:
    """Launch a private loopback cao-server, run one terminal session, and always tear down.

    The bearer token is registered with the scrubber before any request so it can never
    appear in errors or receipts; the operator port 9889 and non-loopback origins are refused.
    """
    token = cao.mint_token()
    ports.scrubber.register_exact_secrets((token,))
    origin = verify_loopback_origin(f"http://127.0.0.1:{cao.allocate_port()}", ports.scrubber)

    def staged(url: str, exe: str) -> EvalResult[MultiplexerRunReceipt]:
        return (
            _stage(ports, request)
            .bind(lambda _n: stage_isolated_tmux(ports, request.trial_root, tmux_bin))
            .bind(lambda iso: _launch(request, ports, cao, token, exe, iso, url))
        )

    path_env = request.spawn_env.get("PATH")
    return origin.bind(
        lambda url: resolve_executable(ports, "cao", cao_server_bin, path_env).bind(
            lambda exe: staged(url, exe)
        )
    )


def _launch(
    request: MultiplexerRunRequest,
    ports: MultiplexerPorts,
    cao: CaoPorts,
    token: str,
    exe: str,
    iso: TmuxIsolation,
    origin: str,
) -> EvalResult[MultiplexerRunReceipt]:
    run = _CaoRun(ports, cao, request, origin, token, cao_session_name(request), iso)
    agents_dir = str(request.trial_root / "cao" / "agents")
    server_args = ("--host", "127.0.0.1", "--port", origin.rsplit(":", 1)[1], "--terminal")
    argv = (exe, *server_args, "tmux", "--agents-dir", agents_dir)
    started = cao.server.start(
        argv,
        env=_server_env(request, iso, token),
        cwd=request.workspace_dir,
        log_path=request.trial_root / "cao" / "cao-server.log",
    )
    match started:
        case Ok(handle):
            return _with_server(run, handle)
        case Error(_):
            _ = kill_isolated_tmux(ports, iso, request.workspace_dir)
            return multiplexer_error("cao_server_exec_failed", ports.scrubber)
