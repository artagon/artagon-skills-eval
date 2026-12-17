"""POSIX symlink(7)-accurate binary trust validation and allowlisted child env."""

from __future__ import annotations

import os
import stat
from collections import deque
from collections.abc import Mapping
from pathlib import Path
from typing import Final

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode

_MAX_SYMLINK_HOPS: Final[int] = 40

_ALLOWED_ENV_KEYS: Final[frozenset[str]] = frozenset(
    {
        "CLICOLOR",
        "CLICOLOR_FORCE",
        "FORCE_COLOR",
        "HOME",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "LOGNAME",
        "NO_COLOR",
        "PATH",
        "RUST_BACKTRACE",
        "RUST_LOG",
        "SHELL",
        "SSL_CERT_DIR",
        "SSL_CERT_FILE",
        "TERM",
        "TMPDIR",
        "TZ",
        "USER",
        "XDG_CACHE_HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_RUNTIME_DIR",
        "XDG_STATE_HOME",
    }
)
_BLOCKED_PREFIXES: Final[tuple[str, ...]] = (
    "ANTHROPIC_",
    "AWS_",
    "AZURE_OPENAI_",
    "CLAUDE_CODE_USE_",
    "CODEX_API_KEY",
    "COPILOT_",
    "DAYTONA_",
    "EVOSKILL_",
    "GEMINI_API_KEY",
    "GITHUB_TOKEN",
    "GH_TOKEN",
    "GOOGLE_API_KEY",
    "GOOGLE_GENAI_",
    "KIMI_",
    "MOONSHOT_",
    "OPENAI_",
    "OPENROUTER_",
)
_BLOCKED_SUBSTRINGS: Final[tuple[str, ...]] = ("API_KEY", "AUTH_TOKEN", "SECRET", "PASSWORD")


def _io_error(message: str) -> DomainError:
    return DomainError(
        message, exit_code=ExitCode.IO_CONFIG, reason_code=ReasonCode.IO_CONFIG_ERROR
    )


def _trusted_uids() -> frozenset[int]:
    return frozenset({0, os.geteuid()})


def _check_dir_stat(st: os.stat_result, label: str, *, allow_root_sticky: bool) -> None:
    if not stat.S_ISDIR(st.st_mode):
        raise _io_error(f"Hook binary ancestor is not a directory: {label}")
    if st.st_uid not in _trusted_uids():
        raise _io_error(f"Hook binary ancestor has untrusted owner: {label}")
    mode = stat.S_IMODE(st.st_mode)
    if mode & 0o022:
        if allow_root_sticky and st.st_uid == 0 and (mode & stat.S_ISVTX):
            return
        raise _io_error(f"Hook binary ancestor is group/world writable: {label}")


def _check_parent_for_step(
    cur: Path,
    *,
    allow_root_sticky: bool,
    euid_set: frozenset[int],
) -> None:
    try:
        parent_st = os.lstat(cur)
    except OSError as exc:
        raise _io_error(f"Cannot stat hook binary ancestor: {cur}") from exc
    if stat.S_ISLNK(parent_st.st_mode):
        if parent_st.st_uid not in euid_set:
            raise _io_error(f"Hook binary symlink ancestor has untrusted owner: {cur}")
        return
    _check_dir_stat(parent_st, str(cur), allow_root_sticky=allow_root_sticky)


def _expand_symlink_hop(
    link_path: Path,
    parent_dir: Path,
    link_st: os.stat_result,
    pending: deque[str],
    euid_set: frozenset[int],
) -> Path:
    if link_st.st_uid not in euid_set:
        raise _io_error(f"Hook binary symlink has untrusted owner: {link_path}")
    # Every symlink hop must sit in a non-group/world-writable directory owned by root or euid.
    _check_parent_for_step(parent_dir, allow_root_sticky=False, euid_set=euid_set)
    try:
        raw_target = os.readlink(link_path)
    except OSError as exc:
        raise _io_error(f"Cannot read hook binary symlink: {link_path}") from exc
    target_path = Path(raw_target)
    if target_path.is_absolute():
        for part in reversed(target_path.parts[1:]):
            pending.appendleft(part)
        return Path(target_path.parts[0])
    for part in reversed(target_path.parts):
        pending.appendleft(part)
    return parent_dir


def _resolve_trusted_hop_by_hop(candidate: Path) -> Path:
    """Resolve every symlink hop one step at a time, validating owner and parent at every hop."""
    if not candidate.is_absolute() or not candidate.parts:
        raise _io_error(f"Hook binary path must be absolute: {candidate}")
    euid_set = _trusted_uids()
    cur = Path(candidate.parts[0])
    pending: deque[str] = deque(candidate.parts[1:])
    hops = 0
    while pending:
        seg = pending.popleft()
        if seg in ("", "."):
            continue
        if seg == "..":
            cur = cur.parent
            continue
        _check_parent_for_step(cur, allow_root_sticky=bool(pending), euid_set=euid_set)
        nxt = cur / seg
        try:
            st = os.lstat(nxt)
        except OSError as exc:
            raise _io_error(f"Cannot stat hook binary path component: {nxt}") from exc
        if stat.S_ISLNK(st.st_mode):
            hops += 1
            if hops > _MAX_SYMLINK_HOPS:
                raise _io_error(f"Too many symlink hops while resolving hook binary: {candidate}")
            cur = _expand_symlink_hop(nxt, cur, st, pending, euid_set)
        else:
            cur = nxt
    return cur


def _validate_canonical_target(canonical: Path) -> None:
    """Open canonical binary with O_NOFOLLOW and verify regular executable permissions."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(canonical, flags)
    except OSError as exc:
        raise _io_error(
            f"Hook binary cannot be opened safely with O_NOFOLLOW: {canonical}"
        ) from exc
    try:
        st = os.fstat(fd)
    finally:
        os.close(fd)
    if not stat.S_ISREG(st.st_mode):
        raise _io_error(f"Hook binary target is not a regular file: {canonical}")
    if st.st_uid not in _trusted_uids():
        raise _io_error(f"Hook binary target has untrusted owner: {canonical}")
    mode = stat.S_IMODE(st.st_mode)
    if mode & 0o022:
        raise _io_error(f"Hook binary target is group/world writable: {canonical}")
    if (mode & 0o111) == 0 or not os.access(canonical, os.X_OK):
        raise _io_error(f"Hook binary target is not executable: {canonical}")


def validate_trusted_binary(candidate: Path) -> Path:
    """Validate every symlink hop, real ancestor directory, and canonical O_NOFOLLOW target."""
    canonical = _resolve_trusted_hop_by_hop(candidate)
    _validate_canonical_target(canonical)
    return canonical


def build_delegate_env(env: Mapping[str, str]) -> dict[str, str]:
    """Build an explicit allowlisted child environment stripping metered billing keys/secrets."""
    out: dict[str, str] = {}
    for key, value in env.items():
        upper = key.upper()
        if any(upper.startswith(prefix) for prefix in _BLOCKED_PREFIXES):
            continue
        if (key in _ALLOWED_ENV_KEYS or key.startswith("AGENT_GEN_HOOK")) and (
            key == "AGENT_GEN_HOOK_TOKEN" or not any(sub in upper for sub in _BLOCKED_SUBSTRINGS)
        ):
            out[key] = value
    return out


__all__ = ["build_delegate_env", "validate_trusted_binary"]
