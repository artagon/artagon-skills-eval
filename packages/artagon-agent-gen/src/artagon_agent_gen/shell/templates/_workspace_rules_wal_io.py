"""Low-level WAL state directory, flock, fsync barriers, and journal I/O primitives."""

from __future__ import annotations

import errno
import fcntl
import json
import os
import stat
from collections.abc import Callable, Sequence
from typing import Final

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.templates.workspace_rules import WORKSPACE_RULE_TARGET_DIRS
from artagon_agent_gen.shell._fs_ops import DIR_OPEN_FLAGS, TMP_OPEN_FLAGS, map_os_error
from artagon_agent_gen.shell.templates._workspace_rules_wal_types import (
    JOURNAL_FILE_NAME as JOURNAL_FILE_NAME,
    JOURNAL_TMP_NAME as JOURNAL_TMP_NAME,
    LOCK_FILE_NAME as LOCK_FILE_NAME,
    MAX_JOURNAL_BYTES as MAX_JOURNAL_BYTES,
    STAGE_DIR_NAME as STAGE_DIR_NAME,
    STATE_DIR_NAME as STATE_DIR_NAME,
    WAL_JOURNAL_VERSION as WAL_JOURNAL_VERSION,
    WalEntryRecord as WalEntryRecord,
    WalFaultHooks as WalFaultHooks,
)

_O_CLOEXEC: Final[int] = getattr(os, "O_CLOEXEC", 0)
_O_NOFOLLOW: Final[int] = getattr(os, "O_NOFOLLOW", 0)
_LOCK_FLAGS: Final[int] = os.O_RDWR | os.O_CREAT | _O_CLOEXEC | _O_NOFOLLOW


def fsync_labeled(fd: int, label: str, hooks: WalFaultHooks) -> None:
    """Fsync descriptor with typed OSError mapping and notify optional trace hook."""
    try:
        os.fsync(fd)
    except OSError as exc:
        raise map_os_error(exc, label) from exc
    if hooks.on_fsync is not None:
        hooks.on_fsync(label)


def unlink_if_present(dir_fd: int, name: str) -> None:
    """Unlink a file under dir_fd, ignoring ENOENT without swallowing other I/O errors."""
    try:
        os.unlink(name, dir_fd=dir_fd)
    except OSError as exc:
        if exc.errno != errno.ENOENT:
            raise map_os_error(exc, name) from exc


def write_temp_and_fsync(
    dir_fd: int,
    name: str,
    payload: bytes,
    mode: int,
    label: str,
    hooks: WalFaultHooks,
) -> tuple[int, int]:
    """Create a fresh O_CREAT|O_EXCL|O_NOFOLLOW file, chmod, write, fsync, and return (dev, ino)."""
    try:
        fd = os.open(name, TMP_OPEN_FLAGS, mode, dir_fd=dir_fd)
    except OSError as exc:
        raise map_os_error(exc, name) from exc
    try:
        os.fchmod(fd, mode)
        view = memoryview(payload)
        while view:
            written = os.write(fd, view)
            view = view[written:]
        st = os.fstat(fd)
        fsync_labeled(fd, label, hooks)
    except OSError as exc:
        os.close(fd)
        unlink_if_present(dir_fd, name)
        raise map_os_error(exc, name) from exc
    except BaseException:
        os.close(fd)
        unlink_if_present(dir_fd, name)
        raise
    os.close(fd)
    return st.st_dev, st.st_ino


def _verify_private_dir_fd(fd: int, root_dev: int, name: str) -> None:
    try:
        st = os.fstat(fd)
    except OSError as exc:
        os.close(fd)
        raise map_os_error(exc, name) from exc
    is_private = (
        stat.S_ISDIR(st.st_mode)
        and st.st_dev == root_dev
        and st.st_uid == os.geteuid()
        and (stat.S_IMODE(st.st_mode) & 0o077) == 0
    )
    if not is_private:
        os.close(fd)
        raise DomainError(
            f"State directory '{name}' failed private 0700 ownership confinement",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
        )


def open_private_subdir(
    parent_fd: int,
    root_dev: int,
    name: str,
    *,
    hooks: WalFaultHooks,
    trigger_mkdir_hook: bool = False,
) -> int:
    """Create or open a private 0700 subdir verified for ownership, mode, and mount."""
    created = False
    try:
        os.mkdir(name, 0o700, dir_fd=parent_fd)
        created = True
    except FileExistsError:
        created = False
    except OSError as exc:
        raise map_os_error(exc, name) from exc
    if created and trigger_mkdir_hook and hooks.after_state_dir_mkdir is not None:
        hooks.after_state_dir_mkdir()
    try:
        fd = os.open(name, DIR_OPEN_FLAGS, dir_fd=parent_fd)
    except OSError as exc:
        raise map_os_error(exc, name) from exc
    _verify_private_dir_fd(fd, root_dev, name)
    return fd


def _check_lock_stat(st: os.stat_result, root_dev: int) -> None:
    is_valid = (
        stat.S_ISREG(st.st_mode)
        and st.st_dev == root_dev
        and st.st_uid == os.geteuid()
        and st.st_nlink == 1
        and (stat.S_IMODE(st.st_mode) & 0o077) == 0
    )
    if not is_valid:
        raise DomainError(
            "Writer lockfile is not a private single-link regular file",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
        )


def _verify_and_lock_fd(fd: int, state_fd: int, root_dev: int) -> None:
    try:
        st = os.fstat(fd)
    except OSError as exc:
        raise map_os_error(exc, LOCK_FILE_NAME) from exc
    _check_lock_stat(st, root_dev)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        raise DomainError(
            "Workspace rules writer lock is held by another process",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.CAS_CONFLICT,
        ) from exc
    except OSError as exc:
        raise map_os_error(exc, LOCK_FILE_NAME) from exc
    try:
        cur = os.lstat(LOCK_FILE_NAME, dir_fd=state_fd)
    except OSError as exc:
        raise map_os_error(exc, LOCK_FILE_NAME) from exc
    if cur.st_ino != st.st_ino or cur.st_dev != st.st_dev:
        raise DomainError(
            "Writer lockfile inode swapped during lock acquisition",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.CAS_CONFLICT,
        )


def acquire_state_writer_lock(state_fd: int, root_dev: int) -> int:
    """Acquire non-blocking exclusive flock on private writer.lock inside state_fd."""
    try:
        fd = os.open(LOCK_FILE_NAME, _LOCK_FLAGS, 0o600, dir_fd=state_fd)
    except OSError as exc:
        raise map_os_error(exc, LOCK_FILE_NAME) from exc
    try:
        _verify_and_lock_fd(fd, state_fd, root_dev)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _step_writable_dir_seg(cur_fd: int, root_dev: int, seg: str, hooks: WalFaultHooks) -> int:
    created = False
    try:
        os.mkdir(seg, 0o755, dir_fd=cur_fd)
        created = True
    except FileExistsError:
        created = False
    except OSError as exc:
        raise map_os_error(exc, seg) from exc
    if created and hooks.after_target_dir_mkdir is not None:
        hooks.after_target_dir_mkdir(seg)
    fsync_labeled(cur_fd, f"mkdir_parent:{seg}", hooks)
    try:
        nxt = os.open(seg, DIR_OPEN_FLAGS, dir_fd=cur_fd)
        nxt_st = os.fstat(nxt)
    except OSError as exc:
        raise map_os_error(exc, seg) from exc
    if not stat.S_ISDIR(nxt_st.st_mode) or nxt_st.st_dev != root_dev:
        os.close(nxt)
        raise DomainError(
            f"Target directory segment '{seg}' crossed mount boundary",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
        )
    return nxt


def open_allowlisted_dir_writable(
    root_fd: int, root_dev: int, target_dir: str, hooks: WalFaultHooks
) -> int:
    """Create/open an allowlisted target directory via O_DIRECTORY|O_NOFOLLOW with parent fsync."""
    if target_dir not in WORKSPACE_RULE_TARGET_DIRS:
        raise DomainError(
            f"Refusing write outside allowlisted directories: {target_dir}",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
        )
    cur_fd = os.dup(root_fd)
    try:
        for seg in target_dir.split("/"):
            nxt = _step_writable_dir_seg(cur_fd, root_dev, seg, hooks)
            os.close(cur_fd)
            cur_fd = nxt
    except BaseException:
        os.close(cur_fd)
        raise
    return cur_fd


def serialize_journal_payload(entries: Sequence[WalEntryRecord]) -> bytes:
    """Serialize v2 WAL journal and fail closed if it exceeds MAX_JOURNAL_BYTES."""
    payload = json.dumps(
        {"version": WAL_JOURNAL_VERSION, "entries": [e.to_dict() for e in entries]},
        sort_keys=True,
    ).encode("utf-8")
    if len(payload) > MAX_JOURNAL_BYTES:
        raise DomainError(
            "Workspace rules recovery journal exceeds maximum serialized size limit",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.IO_CONFIG_ERROR,
            details={"journal_bytes": len(payload), "max_journal_bytes": MAX_JOURNAL_BYTES},
        )
    return payload


def publish_journal(
    state_fd: int,
    entries: Sequence[WalEntryRecord],
    hooks: WalFaultHooks,
    *,
    validate_payload: Callable[[bytes], object] | None = None,
) -> None:
    """Validate size/schema, then persist journal.tmp -> fsync -> rename -> fsync(state_dir_fd)."""
    payload = serialize_journal_payload(entries)
    if validate_payload is not None:
        _ = validate_payload(payload)
    unlink_if_present(state_fd, JOURNAL_TMP_NAME)
    _ = write_temp_and_fsync(state_fd, JOURNAL_TMP_NAME, payload, 0o600, "journal_fd", hooks)
    try:
        os.rename(JOURNAL_TMP_NAME, JOURNAL_FILE_NAME, src_dir_fd=state_fd, dst_dir_fd=state_fd)
    except OSError as exc:
        raise map_os_error(exc, JOURNAL_FILE_NAME) from exc
    if hooks.before_journal_publish_fsync is not None:
        hooks.before_journal_publish_fsync()
    fsync_labeled(state_fd, "state_dir_fd:publish", hooks)
    if hooks.after_journal_publish_fsync is not None:
        hooks.after_journal_publish_fsync()
