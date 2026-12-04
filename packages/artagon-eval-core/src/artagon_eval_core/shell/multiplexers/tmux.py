"""ADR-0010 per-trial tmux isolation: private TMUX_TMPDIR, named `-L` socket, teardown."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.ports.effects import SubprocessRequest
from artagon_eval_core.shell.multiplexers.common import MultiplexerPorts, short_digest

TMUX_CONF = (
    'set-option -g default-command "exec /bin/bash --noprofile --norc"\n'
    "set-option -g status off\n"
    "set-option -sg escape-time 0\n"
)


@dataclass(frozen=True, slots=True)
class TmuxIsolation:
    """Private tmux runtime: every server socket lives under a 0700 trial directory."""

    tmux_tmpdir: Path
    conf_path: Path
    socket_name: str
    tmux_bin: str

    def env(self) -> dict[str, str]:
        return {"TMUX_TMPDIR": str(self.tmux_tmpdir)}


def tmux_socket_name(trial_root: Path) -> str:
    return f"art-eval-{short_digest(str(trial_root), 12)}"


def stage_isolated_tmux(
    ports: MultiplexerPorts, trial_root: Path, tmux_bin: str = "tmux"
) -> EvalResult[TmuxIsolation]:
    """Create `<trial>/tmux` (0700) and `<trial>/tmux.conf` (0600); never touch $TMUX."""
    tmpdir = trial_root / "tmux"
    conf = trial_root / "tmux.conf"
    iso = TmuxIsolation(tmpdir, conf, tmux_socket_name(trial_root), tmux_bin)
    return (
        ports.fs.create_private_dir_0700(tmpdir)
        .bind(lambda _dir: ports.fs.atomic_write_0600(conf, TMUX_CONF.encode("utf-8")))
        .map(lambda _none: iso)
    )


def kill_isolated_tmux(ports: MultiplexerPorts, iso: TmuxIsolation, cwd: Path) -> bool:
    """Kill the named and default servers inside the private TMUX_TMPDIR only.

    Returns False when the port itself failed or timed out; a non-zero exit (no server
    running) is expected after a clean multiplexer shutdown and still counts as success.
    """
    env = HashTrieMap(iso.env())
    outcomes = [
        ports.subprocess.run(
            SubprocessRequest(
                argv=(iso.tmux_bin, "-L", socket, "kill-server"),
                cwd=cwd,
                env=env,
                timeout_seconds=5.0,
            )
        )
        for socket in (iso.socket_name, "default")
    ]
    return all(
        outcome.map(lambda result: not result.timed_out).default_value(False)
        for outcome in outcomes
    )
