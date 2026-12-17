"""Confined descriptor-relative directory traversal and shallow lstat helpers for rules."""

from __future__ import annotations

import errno
import os
import stat
from dataclasses import dataclass
from typing import Final

from artagon_agent_gen.domain.config.drift import DriftKind
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.templates.workspace_rules import WORKSPACE_RULE_TARGET_DIRS
from artagon_agent_gen.shell._fs_ops import DIR_OPEN_FLAGS, READ_OPEN_FLAGS, map_os_error

WORKSPACE_RULE_FILE_MODE: Final[int] = 0o644
MAX_EXISTING_RULE_READ_BYTES: Final[int] = 512_000


@dataclass(frozen=True, slots=True, kw_only=True)
class ShallowDirEntry:
    """Shallow descriptor-relative stat observation without opening untrusted file content."""

    name: str
    kind: str
    st_dev: int
    st_ino: int
    st_nlink: int
    st_mode: int


def _classify_mode_kind(mode: int) -> str:
    if stat.S_ISLNK(mode):
        return "symlink"
    if stat.S_ISDIR(mode):
        return "dir"
    if stat.S_ISREG(mode):
        return "regular"
    return "special"


def _open_verified_subdir(
    cur_fd: int, root_dev: int, seg: str
) -> tuple[int | None, DriftKind | None]:
    try:
        nxt = os.open(seg, DIR_OPEN_FLAGS, dir_fd=cur_fd)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            return None, DriftKind.SYMLINK_REJECTED
        if exc.errno == errno.ENOENT:
            return None, DriftKind.MISSING
        raise map_os_error(exc, seg) from exc
    nxt_st = os.fstat(nxt)
    if not stat.S_ISDIR(nxt_st.st_mode) or nxt_st.st_dev != root_dev:
        os.close(nxt)
        raise DomainError(
            "Workspace rule directory crossed filesystem boundary",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
        )
    return nxt, None


def _step_readonly_dir(cur_fd: int, root_dev: int, seg: str) -> tuple[int | None, DriftKind | None]:
    try:
        st = os.lstat(seg, dir_fd=cur_fd)
    except FileNotFoundError:
        return None, DriftKind.MISSING
    except OSError as exc:
        raise map_os_error(exc, seg) from exc
    if stat.S_ISLNK(st.st_mode):
        return None, DriftKind.SYMLINK_REJECTED
    if not stat.S_ISDIR(st.st_mode):
        return None, DriftKind.MALFORMED_EXISTING
    return _open_verified_subdir(cur_fd, root_dev, seg)


def open_allowlisted_dir_readonly(
    root_fd: int,
    root_dev: int,
    target_dir: str,
) -> tuple[int | None, DriftKind | None]:
    """Walk a 2-segment allowlisted rule dir via O_DIRECTORY|O_NOFOLLOW without creating it."""
    if target_dir not in WORKSPACE_RULE_TARGET_DIRS:
        raise DomainError(
            f"Target directory is outside closed workspace rule allowlist: {target_dir}",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
        )
    cur_fd = os.dup(root_fd)
    try:
        for seg in target_dir.split("/"):
            nxt, drift_kind = _step_readonly_dir(cur_fd, root_dev, seg)
            if nxt is None:
                os.close(cur_fd)
                return None, drift_kind
            os.close(cur_fd)
            cur_fd = nxt
    except BaseException:
        os.close(cur_fd)
        raise
    return cur_fd, None


def scan_shallow_dir_inventory(dir_fd: int) -> tuple[ShallowDirEntry, ...]:
    """Enumerate directory entries using descriptor-relative lstat without opening content."""
    entries: list[ShallowDirEntry] = []
    for name in sorted(os.listdir(dir_fd)):
        st = os.lstat(name, dir_fd=dir_fd)
        entries.append(
            ShallowDirEntry(
                name=name,
                kind=_classify_mode_kind(st.st_mode),
                st_dev=st.st_dev,
                st_ino=st.st_ino,
                st_nlink=st.st_nlink,
                st_mode=st.st_mode,
            )
        )
    return tuple(entries)


def _read_bounded_bytes(fd: int, max_bytes: int) -> bytes | None:
    chunks: list[bytes] = []
    total = 0
    while total <= max_bytes:
        chunk = os.read(fd, max_bytes - total + 1)
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    return None if total > max_bytes else b"".join(chunks)


def read_regular_file_bytes_confined(
    dir_fd: int,
    root_dev: int,
    name: str,
    *,
    max_bytes: int = MAX_EXISTING_RULE_READ_BYTES,
) -> tuple[bytes | None, os.stat_result | None, DriftKind | None]:
    """Read regular single-link file via O_NOFOLLOW|O_NONBLOCK; never opens FIFOs or symlinks."""
    try:
        fd = os.open(name, READ_OPEN_FLAGS, dir_fd=dir_fd)
    except FileNotFoundError:
        return None, None, DriftKind.MISSING
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return None, None, DriftKind.SYMLINK_REJECTED
        if exc.errno == errno.EISDIR:
            return None, None, DriftKind.MALFORMED_EXISTING
        raise map_os_error(exc, name) from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_dev != root_dev or st.st_nlink != 1:
            return None, st, DriftKind.MALFORMED_EXISTING
        data = _read_bounded_bytes(fd, max_bytes)
    except OSError as exc:
        raise map_os_error(exc, name) from exc
    finally:
        os.close(fd)
    if data is None:
        return None, st, DriftKind.MALFORMED_EXISTING
    return data, st, None


__all__ = [
    "MAX_EXISTING_RULE_READ_BYTES",
    "WORKSPACE_RULE_FILE_MODE",
    "ShallowDirEntry",
    "open_allowlisted_dir_readonly",
    "read_regular_file_bytes_confined",
    "scan_shallow_dir_inventory",
]
