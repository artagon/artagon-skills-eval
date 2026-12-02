"""Standalone Herdr driver: isolated workspace env, agent start/send/get, pane capture."""

from __future__ import annotations

import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from expression import Error, Ok
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult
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
    run_checked,
    session_label,
    stage_prompt,
)
from artagon_eval_core.shell.transcript.common import (
    EMPTY_OBJECT,
    JsonObject,
    get_obj,
    get_str,
    is_object,
    load_json,
)

_XDG: Final = (("CONFIG", "config"), ("CACHE", "cache"), ("DATA", "data"), ("STATE", "state"))


@dataclass(frozen=True, slots=True)
class _HerdrRun:
    exe: str
    env: HashTrieMap[str, str]
    pane_env: tuple[tuple[str, str], ...]
    label: str
    prompt: str


@dataclass(frozen=True, slots=True)
class _Handles:
    workspace_id: str
    pane_id: str


def _result(stdout: str) -> JsonObject:
    doc = load_json(stdout).default_value(None)
    return get_obj(doc, "result") if is_object(doc) else EMPTY_OBJECT


def isolated_dirs(trial_root: Path) -> dict[str, str]:
    xdg = trial_root / "xdg"
    dirs = {f"XDG_{key}_HOME": str(xdg / name) for key, name in _XDG}
    dirs["XDG_RUNTIME_DIR"] = str(xdg / "run")
    dirs["TMPDIR"] = str(trial_root / "tmp")
    return dirs


def pane_env_pairs(request: MultiplexerRunRequest) -> tuple[tuple[str, str], ...]:
    """Ordered `--env` pairs: descriptor, zsh home, HOME, TMPDIR, non-secret keys, XDG dirs."""
    root = request.trial_root
    iso = isolated_dirs(root)
    head = (
        ("ARTHARNESS_DESCRIPTOR", str(request.descriptor_path)),
        ("ZDOTDIR", str(root / "pane-home")),
        ("HOME", str(root / "home")),
        ("TMPDIR", iso["TMPDIR"]),
    )
    extra = tuple(
        pair
        for pair in non_secret_pairs(request)
        if pair[0] not in {k for k, _ in head} | iso.keys()
    )
    tail = tuple((key, value) for key, value in iso.items() if key != "TMPDIR")
    return (*head, *extra, *tail)


def _stage(ports: MultiplexerPorts, request: MultiplexerRunRequest) -> EvalResult[None]:
    root = request.trial_root
    pane_home = root / "pane-home"
    dirs = (
        pane_home,
        root / "home",
        root / "tmp",
        root / "herdr",
        root / "xdg",
        *(Path(path) for path in isolated_dirs(root).values() if path != str(root / "tmp")),
    )
    for directory in dirs:
        match ports.fs.create_private_dir_0700(directory):
            case Error(err):
                return Error(err)
            case Ok(_):
                pass
    zshenv = f"unsetopt GLOBAL_RCS\nexport ZDOTDIR={shlex.quote(str(pane_home))}\n"
    return ports.fs.atomic_write_0600(pane_home / ".zshenv", zshenv.encode("utf-8"))


def _prepare(
    ports: MultiplexerPorts, request: MultiplexerRunRequest, herdr_bin: str
) -> EvalResult[_HerdrRun]:
    base_path = request.spawn_env.get("PATH", "/usr/bin:/bin")
    env = build_env(
        request,
        {
            "PATH": f"{request.shim_path.parent}:{base_path}",
            "ZDOTDIR": str(request.trial_root / "pane-home"),
            **isolated_dirs(request.trial_root),
        },
    )
    return resolve_executable(ports, "herdr", herdr_bin, request.spawn_env.get("PATH")).bind(
        lambda exe: _stage(ports, request).bind(
            lambda _n: stage_prompt(ports, request, request.trial_root / "herdr").map(
                lambda prompt: _HerdrRun(
                    exe, env, pane_env_pairs(request), session_label(request), prompt
                )
            )
        )
    )


def _call(
    ports: MultiplexerPorts,
    request: MultiplexerRunRequest,
    run: _HerdrRun,
    *args: str,
    timeout: float = 10.0,
) -> EvalResult[JsonObject]:
    argv = (run.exe, *args)
    return run_checked(
        ports, "herdr", argv, cwd=request.workspace_dir, env=run.env, timeout=timeout
    ).map(lambda result: _result(result.stdout))


def _create(
    ports: MultiplexerPorts, request: MultiplexerRunRequest, run: _HerdrRun
) -> EvalResult[_Handles]:
    env_args = tuple(item for k, v in run.pane_env for item in ("--env", f"{k}={v}"))
    created = _call(
        ports,
        request,
        run,
        "workspace",
        "create",
        "--name",
        run.label,
        "--cwd",
        str(request.workspace_dir),
        "--json",
        *env_args,
        timeout=30.0,
    )

    def handles(result: JsonObject) -> EvalResult[_Handles]:
        ws_id = get_str(get_obj(result, "workspace"), "workspace_id")
        pane_id = get_str(get_obj(result, "root_pane"), "pane_id")
        if ws_id is None or pane_id is None:
            return multiplexer_error("herdr_missing_ids", ports.scrubber)
        return Ok(_Handles(ws_id, pane_id))

    return created.bind(handles)


def _start_agent(
    ports: MultiplexerPorts, request: MultiplexerRunRequest, run: _HerdrRun, pane_id: str
) -> EvalResult[str]:
    # The shim reads the model from the descriptor; herdr receives no model flag.
    started = _call(
        ports,
        request,
        run,
        "agent",
        "start",
        "--pane",
        pane_id,
        "--provider",
        request.harness,
        "--command",
        str(request.shim_path),
        "--json",
        timeout=30.0,
    )

    def agent_id(result: JsonObject) -> EvalResult[str]:
        found = get_str(result, "agent_id") or get_str(get_obj(result, "agent"), "agent_id")
        return Ok(found) if found else multiplexer_error("herdr_missing_agent_id", ports.scrubber)

    return started.bind(agent_id)


def _drive(
    ports: MultiplexerPorts, request: MultiplexerRunRequest, run: _HerdrRun, handles: _Handles
) -> EvalResult[SettleOutcome]:
    def after_start(agent: str) -> EvalResult[SettleOutcome]:
        def poll() -> EvalResult[PollState]:
            return _call(ports, request, run, "agent", "get", agent, "--json").map(
                lambda res: PollState(
                    get_str(get_obj(res, "agent"), "status", "state") or "unknown", ""
                )
            )

        sent = _call(
            ports,
            request,
            run,
            "agent",
            "send",
            agent,
            "--text",
            run.prompt,
            "--json",
            timeout=20.0,
        )
        return sent.bind(lambda _s: poll_until_settled(ports, request, poll)).bind(
            lambda outcome: _call(
                ports, request, run, "pane", "read-text", "--pane", handles.pane_id, "--json"
            ).map(
                lambda res: SettleOutcome(outcome.status, get_str(res, "text") or "", outcome.polls)
            )
        )

    return _start_agent(ports, request, run, handles.pane_id).bind(after_start)


def run_herdr_trial(
    request: MultiplexerRunRequest, ports: MultiplexerPorts, *, herdr_bin: str = "herdr"
) -> EvalResult[MultiplexerRunReceipt]:
    """Create an isolated Herdr workspace, drive one agent, capture, and always close it."""
    return _prepare(ports, request, herdr_bin).bind(
        lambda run: _create(ports, request, run).bind(
            lambda handles: _finish(ports, request, run, handles)
        )
    )


def _finish(
    ports: MultiplexerPorts, request: MultiplexerRunRequest, run: _HerdrRun, handles: _Handles
) -> EvalResult[MultiplexerRunReceipt]:
    outcome = _drive(ports, request, run, handles)
    closed = _call(ports, request, run, "workspace", "close", handles.workspace_id, "--json")
    return outcome.map(
        lambda done: receipt(ports, "herdr", handles.workspace_id, done, teardown_ok=closed.is_ok())
    )
