"""Off-worktree, never-unlinked ``fcntl.flock`` root write locks (WP6).

Lockfiles live under a single canonical per-UID temporary directory
(``/private/tmp/ag-<euid>/locks/<dev>-<ino>.lock`` on macOS,
``/tmp/ag-<euid>/locks/<dev>-<ino>.lock`` on Linux) independent of ambient
``TMPDIR`` and ``XDG_RUNTIME_DIR`` so cooperating writers for the same UID
and target root always contend on the exact same lock inode regardless of
invocation environment.

Every lock directory is created ``0o700``, opened ``O_DIRECTORY | O_NOFOLLOW``, and
``fstat``-verified (directory, owned by ``geteuid()``, no group/other bits); any
violation fails closed with ``4/path_safety_violation``. Lockfiles are never
unlinked, so the inode a peer locks is the inode we lock. After ``flock`` the held
inode is compared against ``lstat(name)``; a mismatch retries once and then fails.

Contention (``LOCK_NB`` would block) and a persistent inode swap both map to
``5/cas_conflict``: another writer is mutating the same root, so the caller's
snapshots may be stale and the remedy matches a CAS conflict (re-plan, retry).
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import os
import stat
import sys
from collections.abc import Generator, Mapping
from pathlib import Path
from typing import Final

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.ports.filesystem import PinnedRootId
from artagon_agent_gen.shell._fs_ops import DIR_OPEN_FLAGS, map_os_error, open_root_dirfd

_O_CLOEXEC: Final[int] = getattr(os, "O_CLOEXEC", 0)
_O_NOFOLLOW: Final[int] = getattr(os, "O_NOFOLLOW", 0)
_LOCK_OPEN_FLAGS: Final[int] = os.O_RDWR | os.O_CREAT | _O_CLOEXEC | _O_NOFOLLOW
_UNSAFE_ERRNOS: Final[frozenset[int]] = frozenset({errno.ELOOP, errno.ENOTDIR})


def _current_euid() -> int:
    return os.geteuid()


def _unsafe(message: str) -> DomainError:
    return DomainError(
        message,
        exit_code=ExitCode.PATH_SAFETY,
        reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
    )


def _conflict(message: str) -> DomainError:
    return DomainError(
        message,
        exit_code=ExitCode.IO_CONFIG,
        reason_code=ReasonCode.CAS_CONFLICT,
    )


def lock_base_dir(env: Mapping[str, str] | None = None) -> tuple[str, tuple[str, ...]]:
    """Return canonical per-UID ``(base_dir, subdirs)`` independent of ``TMPDIR`` and ``XDG_RUNTIME_DIR``."""
    _ = env
    base = (
        "/private/tmp"  # nosec B108
        if sys.platform == "darwin" and os.path.isdir("/private/tmp")
        else "/tmp"  # noqa: S108  # nosec B108
    )
    return base, (f"ag-{_current_euid()}", "locks")


def lock_name(root_id: PinnedRootId) -> str:
    """Return the stable lockfile name for a pinned root."""
    return f"{root_id.dev}-{root_id.ino}.lock"


def _check_private_dir(st: os.stat_result, path_hint: str) -> None:
    if not stat.S_ISDIR(st.st_mode):
        raise _unsafe(f"Lock directory '{path_hint}' is not a directory")
    if st.st_uid != _current_euid():
        raise _unsafe(
            f"Lock directory '{path_hint}' is not owned by the effective user; "
            "remove or reclaim the conflicting path before retrying"
        )
    if stat.S_IMODE(st.st_mode) & 0o077:
        raise _unsafe(
            f"Lock directory '{path_hint}' grants group or other permissions; chmod 0700 required"
        )


def _open_private_dir(parent_fd: int, seg: str, path_hint: str) -> int:
    created = False
    try:
        os.mkdir(seg, 0o700, dir_fd=parent_fd)
        created = True
    except FileExistsError:
        created = False
    except OSError as exc:
        raise map_os_error(exc, path_hint) from exc
    _ = created
    try:
        fd = os.open(seg, DIR_OPEN_FLAGS, dir_fd=parent_fd)
    except OSError as exc:
        if exc.errno in _UNSAFE_ERRNOS:
            raise _unsafe(f"Lock directory '{path_hint}' is a symlink or not a directory") from exc
        raise map_os_error(exc, path_hint) from exc
    try:
        _check_private_dir(os.fstat(fd), path_hint)
    except BaseException:
        os.close(fd)
        raise
    return fd


def open_lock_dir(
    env: Mapping[str, str] | None = None,
    *,
    base_override: tuple[str, tuple[str, ...]] | None = None,
) -> int:
    """Open (creating as needed) the verified per-UID lock directory; caller closes it."""
    base, subdirs = lock_base_dir(env) if base_override is None else base_override
    cur_fd, _ = open_root_dirfd(Path(base))
    cur_path = base
    try:
        for seg in subdirs:
            cur_path = f"{cur_path.rstrip('/')}/{seg}"
            next_fd = _open_private_dir(cur_fd, seg, cur_path)
            os.close(cur_fd)
            cur_fd = next_fd
    except BaseException:
        os.close(cur_fd)
        raise
    return cur_fd


def _check_lockfile(st: os.stat_result) -> None:
    if (
        not stat.S_ISREG(st.st_mode)
        or st.st_uid != _current_euid()
        or st.st_nlink != 1
        or (stat.S_IMODE(st.st_mode) & 0o077) != 0
    ):
        raise _unsafe("Lockfile is not a private single-link regular file")


def _open_lockfile(dir_fd: int, name: str) -> int:
    try:
        fd = os.open(name, _LOCK_OPEN_FLAGS, 0o600, dir_fd=dir_fd)
    except OSError as exc:
        if exc.errno in _UNSAFE_ERRNOS:
            raise _unsafe("Lockfile is a symlink") from exc
        raise map_os_error(exc, name) from exc
    try:
        _check_lockfile(os.fstat(fd))
    except BaseException:
        os.close(fd)
        raise
    return fd


def _flock_nb(fd: int) -> None:
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _same_inode(fd: int, dir_fd: int, name: str) -> bool:
    held = os.fstat(fd)
    try:
        cur = os.lstat(name, dir_fd=dir_fd)
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise map_os_error(exc, name) from exc
    return held.st_ino == cur.st_ino and held.st_dev == cur.st_dev


def _try_lock_once(dir_fd: int, name: str) -> int | None:
    fd = _open_lockfile(dir_fd, name)
    try:
        try:
            _flock_nb(fd)
        except BlockingIOError as exc:
            raise _conflict("Root write lock is held by another writer") from exc
        except OSError as exc:
            raise map_os_error(exc, name) from exc
        if _same_inode(fd, dir_fd, name):
            return fd
    except BaseException:
        os.close(fd)
        raise
    os.close(fd)
    return None


def acquire_lock(dir_fd: int, name: str) -> int:
    """Take ``LOCK_EX | LOCK_NB`` on ``name`` with inode verification (one retry)."""
    for _attempt in range(2):
        fd = _try_lock_once(dir_fd, name)
        if fd is not None:
            return fd
    raise _conflict("Root lockfile inode changed during acquisition")


def _release(lock_fd: int) -> None:
    with contextlib.suppress(OSError):
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
    os.close(lock_fd)


@contextlib.contextmanager
def root_write_lock(
    root_id: PinnedRootId,
    *,
    env: Mapping[str, str] | None = None,
    base_override: tuple[str, tuple[str, ...]] | None = None,
) -> Generator[None]:
    """Hold the exclusive off-worktree write lock for ``root_id`` (never unlinked)."""
    dir_fd = open_lock_dir(os.environ if env is None else env, base_override=base_override)
    try:
        lock_fd = acquire_lock(dir_fd, lock_name(root_id))
    finally:
        os.close(dir_fd)
    try:
        yield
    finally:
        _release(lock_fd)


__all__ = [
    "acquire_lock",
    "lock_base_dir",
    "lock_name",
    "open_lock_dir",
    "root_write_lock",
]
