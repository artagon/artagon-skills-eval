"""Standalone NTM driver: private config, isolated tmux, spawn/send/status/kill lifecycle."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Final

from expression import Error, Ok
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import HarnessName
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
from artagon_eval_core.shell.multiplexers.tmux import (
    TmuxIsolation,
    kill_isolated_tmux,
    stage_isolated_tmux,
)
from artagon_eval_core.shell.transcript.common import (
    get_obj,
    get_seq,
    get_str,
    is_object,
    load_json,
)

HARNESS_TO_NTM_KEY: Final[Mapping[HarnessName, str]] = MappingProxyType(
    {"claude": "cc", "codex": "cod", "agy": "agyx", "copilot": "cop"}
)
NTM_AGENT_NAMES: Final[Mapping[HarnessName, str]] = MappingProxyType(
    {"claude": "claude", "codex": "codex", "agy": "antigravity", "copilot": "copilot"}
)
_XDG = ("config", "data", "state", "cache")


@dataclass(frozen=True, slots=True)
class _NtmRun:
    exe: str
    config_path: Path
    env: HashTrieMap[str, str]
    session: str
    project: str
    label: str
    tmux: TmuxIsolation
    prompt: str


@dataclass(slots=True)
class _StatusTracker:
    successes: int = 0


def render_ntm_config(request: MultiplexerRunRequest, pane_init_delay_ms: int) -> str:
    """TOML with JSON-escaped basic strings; agent-mail and spawn pacing are disabled."""
    agent = NTM_AGENT_NAMES[request.harness]
    return (
        f"projects_base = {json.dumps(str(request.workspace_dir.parent))}\n\n"
        f"[tmux]\npane_init_delay_ms = {pane_init_delay_ms}\n\n"
        "[agent_mail]\nenabled = false\n\n"
        "[spawn_pacing]\nenabled = false\n\n"
        f"[agents]\n{agent} = {json.dumps(str(request.shim_path))}\n"
    )


def render_ntm_agent(request: MultiplexerRunRequest) -> str:
    key = HARNESS_TO_NTM_KEY[request.harness]
    return (
        f"[agent]\nname = {json.dumps(key)}\n"
        f"provider = {json.dumps(NTM_AGENT_NAMES[request.harness])}\n"
        f"command = {json.dumps(str(request.shim_path))}\n"
    )


def parse_ntm_status(stdout: str) -> PollState:
    """Extract `(state, output)` from `ntm status --json` (top-level or first pane/agent)."""
    doc = load_json(stdout).default_value(None)
    if not is_object(doc):
        return PollState("unknown", "")
    panes = get_seq(doc, "panes") or get_seq(doc, "agents")
    first = panes[0] if panes and is_object(panes[0]) else doc
    body = first if is_object(first) else doc
    state = get_str(body, "state", "status") or get_str(get_obj(doc, "session"), "status")
    return PollState(state or "unknown", get_str(body, "output") or get_str(doc, "output") or "")


def _write_config(
    ports: MultiplexerPorts, request: MultiplexerRunRequest, delay_ms: int
) -> EvalResult[Path]:
    ntm_dir = request.trial_root / "ntm"
    dirs = (ntm_dir, ntm_dir / "agents", *(ntm_dir / f"xdg-{name}" for name in _XDG))
    for directory in dirs:
        match ports.fs.create_private_dir_0700(directory):
            case Error(err):
                return Error(err)
            case Ok(_):
                pass
    config_path = ntm_dir / "config.toml"
    agent_path = ntm_dir / "agents" / f"{HARNESS_TO_NTM_KEY[request.harness]}.toml"
    return (
        ports.fs.atomic_write_0600(
            config_path, render_ntm_config(request, delay_ms).encode("utf-8")
        )
        .bind(
            lambda _n: ports.fs.atomic_write_0600(
                agent_path, render_ntm_agent(request).encode("utf-8")
            )
        )
        .map(lambda _n: config_path)
    )


def _env(request: MultiplexerRunRequest, tmux: TmuxIsolation) -> HashTrieMap[str, str]:
    ntm_dir = request.trial_root / "ntm"
    base_path = request.spawn_env.get("PATH", "/usr/bin:/bin")
    overrides = {
        "PATH": f"{request.shim_path.parent}:{base_path}",
        **tmux.env(),
        **{f"XDG_{name.upper()}_HOME": str(ntm_dir / f"xdg-{name}") for name in _XDG},
    }
    return build_env(request, overrides)


def _prepare(
    ports: MultiplexerPorts, request: MultiplexerRunRequest, ntm_bin: str, tmux_bin: str, delay: int
) -> EvalResult[_NtmRun]:
    label = session_label(request)
    project = request.workspace_dir.name
    path_env = request.spawn_env.get("PATH")
    return resolve_executable(ports, "ntm", ntm_bin, path_env).bind(
        lambda exe: _write_config(ports, request, delay).bind(
            lambda cfg: stage_isolated_tmux(ports, request.trial_root, tmux_bin).bind(
                lambda iso: stage_prompt(ports, request, request.trial_root / "ntm").map(
                    lambda prompt: _NtmRun(
                        exe,
                        cfg,
                        _env(request, iso),
                        f"{project}--{label}",
                        project,
                        label,
                        iso,
                        prompt,
                    )
                )
            )
        )
    )


def _cmd(run: _NtmRun, *args: str) -> tuple[str, ...]:
    return (run.exe, "--config", str(run.config_path), *args)


def _spawn_argv(run: _NtmRun, request: MultiplexerRunRequest) -> tuple[str, ...]:
    pane_env = tuple(
        item
        for key, value in non_secret_pairs(request)
        for item in ("--pane-env", f"{key}={value}")
    )
    flags = ("--no-user", "--safety", "--no-recovery", "--no-cass-context")
    agent_flag = f"--{HARNESS_TO_NTM_KEY[request.harness]}=1"
    return _cmd(run, "spawn", run.project, "--label", run.label, *flags, *pane_env, agent_flag)


def _drive(
    ports: MultiplexerPorts, request: MultiplexerRunRequest, run: _NtmRun
) -> EvalResult[SettleOutcome]:
    tracker = _StatusTracker()
    cwd = request.workspace_dir

    def poll() -> EvalResult[PollState]:
        argv = _cmd(run, "status", run.session, "--json")
        match run_checked(ports, "ntm", argv, cwd=cwd, env=run.env, timeout=10.0):
            case Ok(result):
                tracker.successes += 1
                return Ok(parse_ntm_status(result.stdout))
            case Error(_):
                return Ok(PollState("unknown", ""))

    send = _cmd(run, "send", run.session, "--all", run.prompt)
    outcome = run_checked(ports, "ntm", send, cwd=cwd, env=run.env, timeout=30.0).bind(
        lambda _sent: poll_until_settled(ports, request, poll)
    )
    if tracker.successes == 0 and outcome.is_ok():
        return multiplexer_error("ntm_status_failed", ports.scrubber)
    return outcome


def run_ntm_trial(
    request: MultiplexerRunRequest,
    ports: MultiplexerPorts,
    *,
    ntm_bin: str = "ntm",
    tmux_bin: str = "tmux",
    pane_init_delay_ms: int = 1500,
) -> EvalResult[MultiplexerRunReceipt]:
    """Spawn one NTM pane, send the prompt, poll to settle, and always tear down.

    Every failure maps to `MultiplexerError` (exit 8); teardown outcome is recorded on the
    receipt (`teardown_ok`) instead of being silently discarded.
    """
    if not 1 <= pane_init_delay_ms <= 300_000:
        return multiplexer_error("ntm_bad_delay", ports.scrubber)
    prepared = _prepare(ports, request, ntm_bin, tmux_bin, pane_init_delay_ms)
    return prepared.bind(lambda run: _spawn_and_drive(ports, request, run))


def _spawn_and_drive(
    ports: MultiplexerPorts, request: MultiplexerRunRequest, run: _NtmRun
) -> EvalResult[MultiplexerRunReceipt]:
    cwd = request.workspace_dir
    spawn = run_checked(
        ports,
        "ntm",
        _spawn_argv(run, request),
        cwd=cwd,
        env=run.env,
        timeout=min(120.0, request.timeout_seconds),
    )
    match spawn:
        case Error(err):
            _ = kill_isolated_tmux(ports, run.tmux, cwd)
            return Error(err)
        case Ok(_):
            pass
    outcome = _drive(ports, request, run)
    killed = run_checked(
        ports, "ntm", _cmd(run, "kill", run.session, "--force"), cwd=cwd, env=run.env, timeout=10.0
    ).is_ok()
    tmux_ok = kill_isolated_tmux(ports, run.tmux, cwd)
    return outcome.map(
        lambda done: receipt(
            ports,
            "ntm",
            run.session,
            done,
            teardown_ok=killed and tmux_ok,
            socket_name=run.tmux.socket_name,
        )
    )
