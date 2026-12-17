"""Hardened subprocess Git adapter implementing GitPort with sanitized environment."""

from __future__ import annotations

import contextlib
import os
import shutil
import signal
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.primitives import RawSafeRelPath, SafeRelPath
from artagon_agent_gen.shims.paths import validate_safe_rel_path

_SAFE_ENV_KEYS: Final[tuple[str, ...]] = (
    "PATH",
    "HOME",
    "LANG",
    "LC_ALL",
    "TMPDIR",
    "USER",
    "LOGNAME",
    "SYSTEMROOT",
)
_DEFAULT_GIT_TIMEOUT_SECONDS: Final[float] = 10.0


def build_sanitized_git_env(source_env: Mapping[str, str]) -> dict[str, str]:
    """Build a minimal subprocess environment stripping all inherited GIT_* overrides."""
    clean = {
        key: source_env[key]
        for key in _SAFE_ENV_KEYS
        if key in source_env and not key.startswith("GIT_")
    }
    clean["LC_ALL"] = "C"
    clean["GIT_TERMINAL_PROMPT"] = "0"
    return clean


def _resolve_git_binary(override: str | None) -> str | None:
    candidate = override if override is not None else "git"
    resolved = shutil.which(candidate)
    if resolved is None:
        return None
    return resolved


def _run_git_command(
    git_bin: str,
    args: tuple[str, ...],
    *,
    cwd: Path,
    timeout_seconds: float,
) -> tuple[int, bytes]:
    env = build_sanitized_git_env(os.environ)
    argv = [git_bin, *args]
    proc = subprocess.Popen(
        argv,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        shell=False,
        start_new_session=True,
    )
    try:
        stdout, _ = proc.communicate(timeout=timeout_seconds)
    except subprocess.TimeoutExpired as exc:
        _reap_process_group(proc)
        raise DomainError(
            "Git subprocess timed out",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.IO_CONFIG_ERROR,
        ) from exc
    except BaseException:
        _reap_process_group(proc)
        raise
    return proc.returncode, stdout


def _reap_process_group(proc: subprocess.Popen[bytes]) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(OSError):
        _ = proc.wait(timeout=2.0)


@dataclass(frozen=True, slots=True)
class SubprocessGitAdapter:
    """Read-only GitPort adapter executing resolved git binary with shell=False and timeout."""

    timeout_seconds: float = _DEFAULT_GIT_TIMEOUT_SECONDS
    git_executable: str | None = None

    def is_git_worktree(self, root: Path) -> bool:
        """Return True when root is inside an active Git worktree."""
        if not root.is_dir():
            return False
        git_bin = _resolve_git_binary(self.git_executable)
        if git_bin is None:
            return False
        rc, stdout = _run_git_command(
            git_bin,
            ("-C", str(root), "rev-parse", "--is-inside-work-tree"),
            cwd=root,
            timeout_seconds=self.timeout_seconds,
        )
        return rc == 0 and stdout.strip() == b"true"

    def list_tracked_files(self, root: Path) -> tuple[SafeRelPath, ...]:
        """Return sorted tracked relative paths under root via git ls-files -z."""
        if not self.is_git_worktree(root):
            return ()
        git_bin = _resolve_git_binary(self.git_executable)
        if git_bin is None:
            return ()
        rc, stdout = _run_git_command(
            git_bin,
            ("-C", str(root), "ls-files", "-z"),
            cwd=root,
            timeout_seconds=self.timeout_seconds,
        )
        if rc != 0:
            raise DomainError(
                "Failed to list tracked Git files",
                exit_code=ExitCode.IO_CONFIG,
                reason_code=ReasonCode.IO_CONFIG_ERROR,
            )
        tracked: set[SafeRelPath] = set()
        for raw_entry in stdout.split(b"\x00"):
            if not raw_entry:
                continue
            decoded = raw_entry.decode("utf-8", errors="strict")
            tracked.add(RawSafeRelPath(validate_safe_rel_path(decoded)))
        return tuple(sorted(tracked))


__all__ = [
    "SubprocessGitAdapter",
    "build_sanitized_git_env",
]
