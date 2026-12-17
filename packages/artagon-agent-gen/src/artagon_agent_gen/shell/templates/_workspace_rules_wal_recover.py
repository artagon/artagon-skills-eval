"""Idempotent write-ahead journal recovery rollback for workspace rules."""

from __future__ import annotations

import base64
import hashlib
import os
import secrets
import stat
from collections.abc import Mapping

from artagon_agent_gen.domain.config.drift import DriftKind
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.shell._fs_ops import map_os_error
from artagon_agent_gen.shell.templates._workspace_rules_inventory import (
    read_regular_file_bytes_confined,
)
from artagon_agent_gen.shell.templates._workspace_rules_wal_io import (
    JOURNAL_FILE_NAME,
    WalEntryRecord,
    WalFaultHooks,
    fsync_labeled,
    open_allowlisted_dir_writable,
    unlink_if_present,
    write_temp_and_fsync,
)
from artagon_agent_gen.shell.templates._workspace_rules_wal_schema import (
    parse_journal_entries,
    read_confined_journal_bytes,
)


def _cas_conflict(message: str, *, details: Mapping[str, int | str] | None = None) -> DomainError:
    return DomainError(
        message,
        exit_code=ExitCode.IO_CONFIG,
        reason_code=ReasonCode.CAS_CONFLICT,
        details=details,
    )


def _matches_transaction_postimage(
    entry: WalEntryRecord,
    raw: bytes,
    st: os.stat_result,
) -> bool:
    """Prove the current destination is the exact staged inode, mode, and digest of this WAL."""
    if entry.staged_dev is None or entry.staged_ino is None:
        return False
    return (
        st.st_dev == entry.staged_dev
        and st.st_ino == entry.staged_ino
        and stat.S_IMODE(st.st_mode) == entry.expected_mode
        and hashlib.sha256(raw).hexdigest() == entry.expected_post_sha256
    )


def _conflict_for_unowned(entry: WalEntryRecord) -> DomainError:
    if entry.staged_dev is None or entry.staged_ino is None:
        return _cas_conflict(
            f"Legacy WAL v1 entry for {entry.rel_path} lacks staged inode ownership proof; "
            "reconcile with `agent-gen rules check` before removing legacy journal.json",
            details={"journal_version": 1, "rel_path": entry.rel_path},
        )
    return _cas_conflict(
        f"Refusing recovery overwrite/removal of unowned or edited destination {entry.rel_path}"
    )


def _recover_absent_entry(
    dir_fd: int,
    entry: WalEntryRecord,
    raw: bytes | None,
    st: os.stat_result | None,
    err: DriftKind | None,
    hooks: WalFaultHooks,
) -> None:
    if err is DriftKind.MISSING:
        fsync_labeled(dir_fd, f"recover_noop_dir:{entry.target_dir}", hooks)
        return
    if err is not None or raw is None or st is None:
        raise _cas_conflict(f"Refusing recovery overwrite on unsafe destination {entry.rel_path}")
    if not _matches_transaction_postimage(entry, raw, st):
        raise _conflict_for_unowned(entry)
    try:
        os.unlink(entry.leaf_name, dir_fd=dir_fd)
    except OSError as exc:
        raise map_os_error(exc, entry.rel_path) from exc
    if hooks.after_recover_mutation_before_fsync is not None:
        hooks.after_recover_mutation_before_fsync(entry.rel_path)
    fsync_labeled(dir_fd, f"recover_unlink_dir:{entry.target_dir}", hooks)


def _revalidate_before_recovery_rename(
    dir_fd: int,
    root_dev: int,
    entry: WalEntryRecord,
    hooks: WalFaultHooks,
) -> bool:
    """Re-verify target after recover_stage fsync right before rename; True if already restored."""
    cur_raw, cur_st, cur_err = read_regular_file_bytes_confined(dir_fd, root_dev, entry.leaf_name)
    if cur_err is not None or cur_raw is None or cur_st is None:
        raise _cas_conflict(
            f"Intervening deletion or unsafe replacement during recovery staging: {entry.rel_path}"
        )
    cur_sha = hashlib.sha256(cur_raw).hexdigest()
    if cur_sha == entry.preimage_sha256 and stat.S_IMODE(cur_st.st_mode) == entry.preimage_mode:
        fsync_labeled(dir_fd, f"recover_noop_dir:{entry.target_dir}", hooks)
        return True
    if not _matches_transaction_postimage(entry, cur_raw, cur_st):
        raise _cas_conflict(
            f"Intervening edit or mode change during recovery staging: {entry.rel_path}"
        )
    return False


def _restore_preimage_bytes(
    dir_fd: int,
    root_dev: int,
    stage_fd: int,
    entry: WalEntryRecord,
    pre_b64: str,
    pre_sha: str,
    pre_mode: int,
    hooks: WalFaultHooks,
) -> None:
    pre_bytes = base64.b64decode(pre_b64.encode("ascii"), validate=True)
    if hashlib.sha256(pre_bytes).hexdigest() != pre_sha:
        raise DomainError(
            f"Corrupt recovery preimage digest for {entry.rel_path}",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.IO_CONFIG_ERROR,
        )
    tmp_name = f"rec-{secrets.token_hex(8)}.tmp"
    _ = write_temp_and_fsync(stage_fd, tmp_name, pre_bytes, pre_mode, "recover_stage", hooks)
    try:
        if _revalidate_before_recovery_rename(dir_fd, root_dev, entry, hooks):
            unlink_if_present(stage_fd, tmp_name)
            return
        os.rename(tmp_name, entry.leaf_name, src_dir_fd=stage_fd, dst_dir_fd=dir_fd)
    except OSError as exc:
        unlink_if_present(stage_fd, tmp_name)
        raise map_os_error(exc, entry.rel_path) from exc
    except BaseException:
        unlink_if_present(stage_fd, tmp_name)
        raise
    if hooks.after_recover_mutation_before_fsync is not None:
        hooks.after_recover_mutation_before_fsync(entry.rel_path)
    fsync_labeled(dir_fd, f"recover_dir:{entry.target_dir}", hooks)


def _recover_existing_entry(
    dir_fd: int,
    root_dev: int,
    stage_fd: int,
    entry: WalEntryRecord,
    raw: bytes | None,
    st: os.stat_result | None,
    err: DriftKind | None,
    hooks: WalFaultHooks,
) -> None:
    if (
        entry.preimage_bytes_b64 is None
        or entry.preimage_sha256 is None
        or entry.preimage_mode is None
    ):
        raise DomainError(
            f"Incomplete journal preimage for {entry.rel_path}",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.IO_CONFIG_ERROR,
        )
    if err is not None or raw is None or st is None:
        raise _cas_conflict(
            f"Refusing recovery over missing or unsafe existing destination {entry.rel_path}"
        )
    actual_sha = hashlib.sha256(raw).hexdigest()
    if actual_sha == entry.preimage_sha256 and stat.S_IMODE(st.st_mode) == entry.preimage_mode:
        fsync_labeled(dir_fd, f"recover_noop_dir:{entry.target_dir}", hooks)
        return
    if not _matches_transaction_postimage(entry, raw, st):
        raise _conflict_for_unowned(entry)
    _restore_preimage_bytes(
        dir_fd,
        root_dev,
        stage_fd,
        entry,
        entry.preimage_bytes_b64,
        entry.preimage_sha256,
        entry.preimage_mode,
        hooks,
    )


def _recover_single_entry(
    root_fd: int,
    root_dev: int,
    stage_fd: int,
    entry: WalEntryRecord,
    hooks: WalFaultHooks,
) -> None:
    if hooks.during_recovery is not None:
        hooks.during_recovery(entry.rel_path)
    dir_fd = open_allowlisted_dir_writable(root_fd, root_dev, entry.target_dir, hooks)
    try:
        raw, st, err = read_regular_file_bytes_confined(dir_fd, root_dev, entry.leaf_name)
        if entry.absent:
            _recover_absent_entry(dir_fd, entry, raw, st, err, hooks)
        else:
            _recover_existing_entry(dir_fd, root_dev, stage_fd, entry, raw, st, err, hooks)
    finally:
        os.close(dir_fd)


def recover_journal_entries(
    root_fd: int,
    root_dev: int,
    stage_fd: int,
    entries: tuple[WalEntryRecord, ...],
    hooks: WalFaultHooks,
) -> None:
    """Roll back entries in reverse order; continue rolling back unaffected entries on conflict."""
    first_conflict: DomainError | None = None
    for entry in reversed(entries):
        try:
            _recover_single_entry(root_fd, root_dev, stage_fd, entry, hooks)
        except DomainError as exc:
            if exc.reason_code is ReasonCode.CAS_CONFLICT:
                if first_conflict is None:
                    first_conflict = exc
                continue
            raise
    if first_conflict is not None:
        raise first_conflict


def recover_unresolved_journal(
    root_fd: int,
    root_dev: int,
    state_fd: int,
    stage_fd: int,
    hooks: WalFaultHooks,
) -> bool:
    """Idempotently roll back an unresolved journal if present; returns True when recovered."""
    raw = read_confined_journal_bytes(state_fd, root_dev)
    if raw is None:
        return False
    entries = parse_journal_entries(raw)
    recover_journal_entries(root_fd, root_dev, stage_fd, entries, hooks)
    retire_journal_file(state_fd, "state_dir_fd:recover_unlink", hooks, fire_hooks=False)
    return True


def retire_journal_file(
    state_fd: int,
    label: str,
    hooks: WalFaultHooks,
    *,
    fire_hooks: bool,
) -> None:
    """Unlink journal.json and fsync state_dir_fd with optional fault hooks."""
    try:
        os.unlink(JOURNAL_FILE_NAME, dir_fd=state_fd)
    except OSError as exc:
        raise map_os_error(exc, JOURNAL_FILE_NAME) from exc
    if fire_hooks and hooks.before_journal_unlink_fsync is not None:
        hooks.before_journal_unlink_fsync()
    fsync_labeled(state_fd, label, hooks)
    if fire_hooks and hooks.after_journal_unlink_fsync is not None:
        hooks.after_journal_unlink_fsync()


def cleanup_stage_dir(stage_fd: int) -> None:
    """Remove any leftover temporary staged files inside the private stage directory."""
    for name in os.listdir(stage_fd):
        unlink_if_present(stage_fd, name)


__all__ = [
    "cleanup_stage_dir",
    "parse_journal_entries",
    "recover_journal_entries",
    "recover_unresolved_journal",
    "retire_journal_file",
]
