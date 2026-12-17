"""Low-level confined leaf read, CAS verification, mode clamping, and atomic staging."""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import os
import secrets
import stat
from collections.abc import Callable
from typing import Final

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.primitives import RawSha256Hex, SafeRelPath
from artagon_agent_gen.ports.filesystem import ExistingFileSnapshot
from artagon_agent_gen.shell._fs_ops import (
    O_NONBLOCK_FLAG,
    READ_OPEN_FLAGS,
    TMP_OPEN_FLAGS,
    map_os_error,
)

DEFAULT_MAX_READ_BYTES: Final[int] = 16 * 1024 * 1024
_READ_CHUNK_BYTES: Final[int] = 65536


def _clear_nonblock(fd: int) -> None:
    if O_NONBLOCK_FLAG == 0:
        return
    flags = fcntl.fcntl(fd, fcntl.F_GETFL)
    _ = fcntl.fcntl(fd, fcntl.F_SETFL, flags & ~O_NONBLOCK_FLAG)


def _read_fd_bounded(fd: int, max_bytes: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while chunk := os.read(fd, _READ_CHUNK_BYTES):
        total += len(chunk)
        if total > max_bytes:
            raise DomainError(
                "Regular file exceeded maximum readable byte limit",
                exit_code=ExitCode.IO_CONFIG,
                reason_code=ReasonCode.IO_CONFIG_ERROR,
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _validate_leaf_stat(st: os.stat_result, root_dev: int, max_bytes: int) -> None:
    if st.st_dev != root_dev:
        raise DomainError(
            "Mount boundary crossing on leaf file is forbidden",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
        )
    if not stat.S_ISREG(st.st_mode):
        raise DomainError(
            "Target path is not a regular file",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.SPECIAL_FILE_REJECTED,
        )
    if st.st_nlink != 1:
        raise DomainError(
            "Hardlinked file (st_nlink != 1) is forbidden",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.HARDLINK_REJECTED,
        )
    if st.st_size > max_bytes:
        raise DomainError(
            "Regular file exceeded maximum readable byte limit",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.IO_CONFIG_ERROR,
        )


def read_leaf_snapshot(
    parent_fd: int,
    root_dev: int,
    rel_path: SafeRelPath,
    leaf: str,
    *,
    max_bytes: int = DEFAULT_MAX_READ_BYTES,
) -> ExistingFileSnapshot:
    """Open and read a regular leaf file safely using O_NONBLOCK and st_nlink == 1 checks."""
    try:
        file_fd = os.open(leaf, READ_OPEN_FLAGS, dir_fd=parent_fd)
    except FileNotFoundError:
        return ExistingFileSnapshot(rel_path=rel_path, exists=False)
    except OSError as exc:
        raise map_os_error(exc, str(rel_path)) from exc
    try:
        st = os.fstat(file_fd)
        _validate_leaf_stat(st, root_dev, max_bytes)
        _clear_nonblock(file_fd)
        data = _read_fd_bounded(file_fd, max_bytes)
    except OSError as exc:
        raise map_os_error(exc, str(rel_path)) from exc
    finally:
        os.close(file_fd)
    digest = RawSha256Hex(hashlib.sha256(data).hexdigest())
    return ExistingFileSnapshot(
        rel_path=rel_path,
        exists=True,
        content=data,
        sha256=digest,
        mode=stat.S_IMODE(st.st_mode),
        ino=st.st_ino,
        mtime_ns=st.st_mtime_ns,
    )


def verify_cas_snapshot(
    expected: ExistingFileSnapshot | None,
    current: ExistingFileSnapshot,
) -> None:
    """Verify current leaf snapshot matches expected (sha256, ino, mtime_ns) for CAS safety."""
    if expected is None:
        return
    if not expected.exists:
        if current.exists:
            raise DomainError(
                "CAS conflict: file was created concurrently",
                exit_code=ExitCode.IO_CONFIG,
                reason_code=ReasonCode.CAS_CONFLICT,
            )
        return
    if not current.exists:
        raise DomainError(
            "CAS conflict: file was removed concurrently",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.CAS_CONFLICT,
        )
    if (
        current.sha256 != expected.sha256
        or current.ino != expected.ino
        or current.mtime_ns != expected.mtime_ns
    ):
        raise DomainError(
            "CAS conflict: file was modified concurrently",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.CAS_CONFLICT,
        )


def _validate_mode_bits(mode: int) -> int:
    if isinstance(mode, bool) or mode < 0 or mode > 0o777:
        raise DomainError(
            "Invalid POSIX file permission mode",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.IO_CONFIG_ERROR,
        )
    return mode


def compute_effective_mode(
    requested_mode: int,
    existing_mode: int | None,
    max_mode: int | None,
    preserve_existing_mode: bool,
) -> int:
    """Preserve existing file mode clamped to <= max_mode without widening permissions."""
    clean_requested = _validate_mode_bits(requested_mode)
    clean_max = _validate_mode_bits(max_mode) if max_mode is not None else None
    if existing_mode is not None and preserve_existing_mode:
        cap = clean_max if clean_max is not None else clean_requested
        return existing_mode & cap
    return (clean_requested & clean_max) if clean_max is not None else clean_requested


def write_all_bytes(fd: int, payload: bytes) -> None:
    """Write all bytes to fd, failing closed if os.write returns <= 0."""
    view = memoryview(payload)
    offset = 0
    while offset < len(view):
        written = os.write(fd, view[offset:])
        if written <= 0:
            raise DomainError(
                "Short write returned zero bytes",
                exit_code=ExitCode.IO_CONFIG,
                reason_code=ReasonCode.IO_CONFIG_ERROR,
            )
        offset += written


def _unlink_quiet(parent_fd: int, name: str) -> None:
    with contextlib.suppress(OSError):
        os.unlink(name, dir_fd=parent_fd)


def _stage_temp(parent_fd: int, leaf: str, payload: bytes, mode: int) -> tuple[str, os.stat_result]:
    """Create, fill, chmod, and fsync a sibling temp file; return (name, stat)."""
    tmp_name = f".{leaf}.agentgen.{secrets.token_hex(8)}.tmp"
    try:
        tmp_fd = os.open(tmp_name, TMP_OPEN_FLAGS, 0o600, dir_fd=parent_fd)
    except OSError as exc:
        raise map_os_error(exc, leaf) from exc
    try:
        write_all_bytes(tmp_fd, payload)
        os.fchmod(tmp_fd, mode)
        os.fsync(tmp_fd)
        st_new = os.fstat(tmp_fd)
    except OSError as exc:
        _close_and_unlink(parent_fd, tmp_fd, tmp_name)
        raise map_os_error(exc, leaf) from exc
    except BaseException:
        _close_and_unlink(parent_fd, tmp_fd, tmp_name)
        raise
    try:
        os.close(tmp_fd)
    except OSError as exc:
        _unlink_quiet(parent_fd, tmp_name)
        raise map_os_error(exc, leaf) from exc
    return tmp_name, st_new


def _close_and_unlink(parent_fd: int, tmp_fd: int, tmp_name: str) -> None:
    with contextlib.suppress(OSError):
        os.close(tmp_fd)
    _unlink_quiet(parent_fd, tmp_name)


def _fsync_parent(parent_fd: int, leaf: str) -> None:
    try:
        os.fsync(parent_fd)
    except OSError as exc:
        raise map_os_error(exc, leaf) from exc


def stage_and_replace_leaf(
    parent_fd: int,
    leaf: str,
    payload: bytes,
    mode: int,
    *,
    verify_root: Callable[[], None],
) -> os.stat_result:
    """Stage sibling temp file via dir_fd, fsync, atomically replace leaf, and fsync parent."""
    tmp_name, st_new = _stage_temp(parent_fd, leaf, payload, mode)
    try:
        verify_root()
        os.replace(tmp_name, leaf, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
    except OSError as exc:
        _unlink_quiet(parent_fd, tmp_name)
        raise map_os_error(exc, leaf) from exc
    except BaseException:
        _unlink_quiet(parent_fd, tmp_name)
        raise
    _fsync_parent(parent_fd, leaf)
    return st_new


def stage_and_link_leaf(
    parent_fd: int,
    leaf: str,
    payload: bytes,
    mode: int,
    *,
    verify_root: Callable[[], None],
) -> os.stat_result:
    """Create an absent leaf without clobbering: stage temp, ``linkat`` (EEXIST => CAS), unlink temp."""
    tmp_name, st_new = _stage_temp(parent_fd, leaf, payload, mode)
    try:
        verify_root()
        os.link(
            tmp_name,
            leaf,
            src_dir_fd=parent_fd,
            dst_dir_fd=parent_fd,
            follow_symlinks=False,
        )
    except FileExistsError as exc:
        raise DomainError(
            "CAS conflict: absent target was created concurrently",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.CAS_CONFLICT,
        ) from exc
    except OSError as exc:
        raise map_os_error(exc, leaf) from exc
    finally:
        _unlink_quiet(parent_fd, tmp_name)
    _fsync_parent(parent_fd, leaf)
    return st_new


__all__ = [
    "DEFAULT_MAX_READ_BYTES",
    "compute_effective_mode",
    "read_leaf_snapshot",
    "stage_and_link_leaf",
    "stage_and_replace_leaf",
    "verify_cas_snapshot",
    "write_all_bytes",
]
