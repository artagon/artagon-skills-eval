"""Low-level POSIX dir_fd confinement, errno mapping, and descent helpers."""

from __future__ import annotations

import contextlib
import errno
import os
import platform
import stat
from pathlib import Path
from typing import Final

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.primitives import RawSafeRelPath, SafeRelPath
from artagon_agent_gen.shims.paths import validate_safe_rel_path

_O_CLOEXEC: Final[int] = getattr(os, "O_CLOEXEC", 0)
_O_DIRECTORY: Final[int] = getattr(os, "O_DIRECTORY", 0)
_O_NOFOLLOW: Final[int] = getattr(os, "O_NOFOLLOW", 0)
_O_NONBLOCK: Final[int] = getattr(os, "O_NONBLOCK", 0)

DIR_OPEN_FLAGS: Final[int] = os.O_RDONLY | _O_CLOEXEC | _O_DIRECTORY | _O_NOFOLLOW
READ_OPEN_FLAGS: Final[int] = os.O_RDONLY | _O_CLOEXEC | _O_NOFOLLOW | _O_NONBLOCK
TMP_OPEN_FLAGS: Final[int] = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_CLOEXEC | _O_NOFOLLOW
O_NONBLOCK_FLAG: Final[int] = _O_NONBLOCK

_DARWIN_SYSTEM_ROOT_NAMES: Final[frozenset[str]] = frozenset({"var", "tmp", "etc"})


def map_os_error(exc: OSError, context: str) -> DomainError:
    """Map POSIX confinement/I/O errnos to normative DomainError exit codes."""
    err_no = exc.errno
    if err_no == errno.ELOOP:
        return DomainError(
            f"Symlink component rejected: {context}",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.SYMLINK_REJECTED,
        )
    if err_no == errno.EISDIR:
        return DomainError(
            f"Directory target rejected: {context}",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.SPECIAL_FILE_REJECTED,
        )
    if err_no in (errno.ENOTDIR, errno.EXDEV):
        return DomainError(
            f"Path confinement error: {context}",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
        )
    return DomainError(
        f"Filesystem I/O error: {context}",
        exit_code=ExitCode.IO_CONFIG,
        reason_code=ReasonCode.IO_CONFIG_ERROR,
    )


def validate_rel_path_or_raise(rel_path: str) -> SafeRelPath:
    """Validate a relative path via pure shims and map failures to PATH_SAFETY."""
    try:
        return RawSafeRelPath(validate_safe_rel_path(rel_path))
    except ValueError as exc:
        raise DomainError(
            "Invalid relative path",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
        ) from exc


def _is_allowed_darwin_system_link(cur: Path, depth: int) -> bool:
    if platform.system() != "Darwin" or depth != 1:
        return False
    if cur.name not in _DARWIN_SYSTEM_ROOT_NAMES:
        return False
    return os.path.realpath(cur) == f"/private/{cur.name}"


def _check_single_root_component(cur: Path, depth: int) -> None:
    try:
        st = os.lstat(cur)
    except OSError as exc:
        raise map_os_error(exc, cur.name or "/") from exc
    if stat.S_ISLNK(st.st_mode):
        if _is_allowed_darwin_system_link(cur, depth):
            return
        raise DomainError(
            "Symlink component in root path is forbidden",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.SYMLINK_REJECTED,
        )
    if not stat.S_ISDIR(st.st_mode):
        raise DomainError(
            "Root path component is not a directory",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
        )


def check_root_ancestors(path: Path) -> Path:
    """Verify every uncanonicalized root ancestor is a non-symlink dir (Darwin system links allowed)."""
    if "\x00" in str(path):
        raise DomainError(
            "NUL byte in root path is forbidden",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
        )
    norm = Path(os.path.abspath(path))
    cur = Path(norm.anchor or "/")
    for depth, part in enumerate(norm.parts[1:], start=1):
        cur = cur / part
        _check_single_root_component(cur, depth)
    return Path(os.path.realpath(norm))


def _resolve_root_walk_parts(norm: Path) -> tuple[str, ...]:
    parts = norm.parts[1:]
    if (
        parts
        and platform.system() == "Darwin"
        and parts[0] in _DARWIN_SYSTEM_ROOT_NAMES
        and _is_allowed_darwin_system_link(Path("/") / parts[0], 1)
    ):
        return ("private", *parts)
    return parts


def open_root_dirfd(path: Path) -> tuple[int, Path]:
    """Acquire a root directory handle via O_DIRECTORY|O_NOFOLLOW dirfd descent from `/`."""
    if "\x00" in str(path):
        raise DomainError(
            "NUL byte in root path is forbidden",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
        )
    norm = Path(os.path.abspath(path))
    walk_parts = _resolve_root_walk_parts(norm)
    try:
        dfd = os.open("/", os.O_RDONLY | _O_CLOEXEC | _O_DIRECTORY)
    except OSError as exc:
        raise map_os_error(exc, "/") from exc
    seg = "/"
    try:
        for seg in walk_parts:
            nxt = os.open(seg, DIR_OPEN_FLAGS, dir_fd=dfd)
            os.close(dfd)
            dfd = nxt
    except OSError as exc:
        mapped = _map_dir_open_error(exc, dfd, seg)
        os.close(dfd)
        raise mapped from exc
    return dfd, Path("/", *walk_parts)


def _mkdir_if_needed(cur_fd: int, seg: str, dir_mode: int) -> None:
    try:
        os.mkdir(seg, dir_mode, dir_fd=cur_fd)
    except FileExistsError:
        return
    except OSError as exc:
        raise map_os_error(exc, seg) from exc


def _check_dir_stat(st: os.stat_result, root_dev: int) -> None:
    if not stat.S_ISDIR(st.st_mode) or st.st_dev != root_dev:
        raise DomainError(
            "Directory descent failed confinement or mount boundary check",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
        )


def verify_dir_fd(next_fd: int, root_dev: int) -> None:
    try:
        _check_dir_stat(os.fstat(next_fd), root_dev)
    except BaseException:
        os.close(next_fd)
        raise


def _map_dir_open_error(exc: OSError, cur_fd: int, seg: str) -> DomainError:
    if exc.errno == errno.ENOTDIR:
        with contextlib.suppress(OSError):
            if stat.S_ISLNK(os.lstat(seg, dir_fd=cur_fd).st_mode):
                return DomainError(
                    f"Symlink component rejected: {seg}",
                    exit_code=ExitCode.PATH_SAFETY,
                    reason_code=ReasonCode.SYMLINK_REJECTED,
                )
    return map_os_error(exc, seg)


def _step_single_dir(
    cur_fd: int,
    root_dev: int,
    seg: str,
    *,
    create: bool,
    dir_mode: int,
) -> int | None:
    if create:
        _mkdir_if_needed(cur_fd, seg, dir_mode)
    try:
        next_fd = os.open(seg, DIR_OPEN_FLAGS, dir_fd=cur_fd)
    except FileNotFoundError as exc:
        if not create:
            return None
        raise map_os_error(exc, seg) from exc
    except OSError as exc:
        raise _map_dir_open_error(exc, cur_fd, seg) from exc
    verify_dir_fd(next_fd, root_dev)
    return next_fd


def descend_dir(
    root_fd: int,
    root_dev: int,
    parts: tuple[str, ...],
    *,
    create: bool,
    dir_mode: int = 0o755,
) -> int | None:
    """Descend dir segments via O_DIRECTORY | O_NOFOLLOW checking st_dev at every step."""
    cur_fd = os.dup(root_fd)
    try:
        for seg in parts:
            next_fd = _step_single_dir(cur_fd, root_dev, seg, create=create, dir_mode=dir_mode)
            if next_fd is None:
                os.close(cur_fd)
                return None
            os.close(cur_fd)
            cur_fd = next_fd
    except BaseException:
        os.close(cur_fd)
        raise
    return cur_fd


__all__ = [
    "DIR_OPEN_FLAGS",
    "O_NONBLOCK_FLAG",
    "READ_OPEN_FLAGS",
    "TMP_OPEN_FLAGS",
    "check_root_ancestors",
    "descend_dir",
    "map_os_error",
    "validate_rel_path_or_raise",
    "verify_dir_fd",
]
