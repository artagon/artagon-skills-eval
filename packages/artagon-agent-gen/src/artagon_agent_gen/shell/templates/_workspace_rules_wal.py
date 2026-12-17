"""Transactional write-ahead commit orchestration for workspace rules."""

from __future__ import annotations

import base64
import fcntl
import hashlib
import os
import secrets
import stat
from collections.abc import Sequence
from dataclasses import dataclass

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.templates.workspace_rules import RenderedWorkspaceRuleFile
from artagon_agent_gen.shell.templates._workspace_rules_inventory import (
    WORKSPACE_RULE_FILE_MODE,
    open_allowlisted_dir_readonly,
    read_regular_file_bytes_confined,
)
from artagon_agent_gen.shell.templates._workspace_rules_wal_io import (
    JOURNAL_FILE_NAME,
    STAGE_DIR_NAME,
    STATE_DIR_NAME,
    WalEntryRecord,
    WalFaultHooks,
    acquire_state_writer_lock,
    fsync_labeled,
    open_allowlisted_dir_writable,
    open_private_subdir,
    publish_journal,
    unlink_if_present,
    write_temp_and_fsync,
)
from artagon_agent_gen.shell.templates._workspace_rules_wal_recover import (
    recover_journal_entries,
    recover_unresolved_journal,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class WalApplyResult:
    """Outcome of one transactional workspace rules compile."""

    written: tuple[str, ...]
    unchanged: tuple[str, ...]
    recovered_journal: bool


def _absent_entry(item: RenderedWorkspaceRuleFile, leaf: str) -> WalEntryRecord:
    return WalEntryRecord(
        rel_path=str(item.rel_path),
        target_dir=item.target_dir,
        leaf_name=leaf,
        expected_post_sha256=str(item.sha256),
        expected_mode=WORKSPACE_RULE_FILE_MODE,
        absent=True,
    )


def _record_from_existing_bytes(
    item: RenderedWorkspaceRuleFile,
    leaf: str,
    raw: bytes,
    st: os.stat_result,
) -> tuple[WalEntryRecord | None, bool]:
    actual_sha = hashlib.sha256(raw).hexdigest()
    actual_mode = stat.S_IMODE(st.st_mode)
    if actual_sha == str(item.sha256) and actual_mode == WORKSPACE_RULE_FILE_MODE:
        return None, True
    return (
        WalEntryRecord(
            rel_path=str(item.rel_path),
            target_dir=item.target_dir,
            leaf_name=leaf,
            expected_post_sha256=str(item.sha256),
            expected_mode=WORKSPACE_RULE_FILE_MODE,
            absent=False,
            preimage_bytes_b64=base64.b64encode(raw).decode("ascii"),
            preimage_sha256=actual_sha,
            preimage_mode=actual_mode,
            preimage_dev=st.st_dev,
            preimage_ino=st.st_ino,
        ),
        False,
    )


def _snapshot_preimage(
    root_fd: int,
    root_dev: int,
    item: RenderedWorkspaceRuleFile,
) -> tuple[WalEntryRecord | None, bool]:
    leaf = str(item.rel_path).rsplit("/", 1)[1]
    dir_fd, dir_drift = open_allowlisted_dir_readonly(root_fd, root_dev, item.target_dir)
    if dir_fd is None:
        if dir_drift is not None and dir_drift.value != "missing":
            raise DomainError(
                f"Refusing compile into unsafe target directory {item.target_dir}",
                exit_code=ExitCode.PATH_SAFETY,
                reason_code=ReasonCode.SYMLINK_REJECTED,
            )
        return _absent_entry(item, leaf), False
    try:
        raw, st, err = read_regular_file_bytes_confined(dir_fd, root_dev, leaf)
    finally:
        os.close(dir_fd)
    if raw is None and st is None:
        return _absent_entry(item, leaf), False
    if err is not None or raw is None or st is None:
        raise DomainError(
            f"Refusing compile over symlink, special file, or hardlink: {item.rel_path}",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
        )
    return _record_from_existing_bytes(item, leaf, raw, st)


def _revalidate_before_rename(dir_fd: int, root_dev: int, entry: WalEntryRecord) -> None:
    if entry.absent:
        try:
            _ = os.lstat(entry.leaf_name, dir_fd=dir_fd)
        except FileNotFoundError:
            return
        raise DomainError(
            f"Intervening file created before rename: {entry.rel_path}",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.CAS_CONFLICT,
        )
    raw, st, err = read_regular_file_bytes_confined(dir_fd, root_dev, entry.leaf_name)
    if err is not None or raw is None or st is None:
        raise DomainError(
            f"Intervening file removal or type change before rename: {entry.rel_path}",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.CAS_CONFLICT,
        )
    if (
        st.st_dev != entry.preimage_dev
        or st.st_ino != entry.preimage_ino
        or stat.S_IMODE(st.st_mode) != entry.preimage_mode
        or hashlib.sha256(raw).hexdigest() != entry.preimage_sha256
    ):
        raise DomainError(
            f"Intervening edit, inode swap, or mode change before rename: {entry.rel_path}",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.CAS_CONFLICT,
        )


def _cleanup_stage_dir(stage_fd: int) -> None:
    for name in os.listdir(stage_fd):
        unlink_if_present(stage_fd, name)


def _commit_staged_entries(
    root_fd: int,
    root_dev: int,
    stage_fd: int,
    staged_pairs: Sequence[tuple[WalEntryRecord, str]],
    hooks: WalFaultHooks,
    committed_out: list[WalEntryRecord],
) -> None:
    target_fds: dict[str, int] = {}
    try:
        for entry, staged_name in staged_pairs:
            dir_fd = target_fds.get(entry.target_dir)
            if dir_fd is None:
                dir_fd = open_allowlisted_dir_writable(root_fd, root_dev, entry.target_dir, hooks)
                target_fds[entry.target_dir] = dir_fd
            if hooks.before_destination_rename is not None:
                hooks.before_destination_rename(entry.rel_path)
            _revalidate_before_rename(dir_fd, root_dev, entry)
            os.rename(staged_name, entry.leaf_name, src_dir_fd=stage_fd, dst_dir_fd=dir_fd)
            committed_out.append(entry)
            if hooks.after_destination_rename is not None:
                hooks.after_destination_rename(entry.rel_path)
        for target_dir, dir_fd in sorted(target_fds.items()):
            fsync_labeled(dir_fd, f"target_dir_fd:{target_dir}", hooks)
    finally:
        for dir_fd in target_fds.values():
            os.close(dir_fd)


def _build_wal_plan(
    root_fd: int,
    root_dev: int,
    rendered_files: Sequence[RenderedWorkspaceRuleFile],
) -> tuple[list[tuple[WalEntryRecord, RenderedWorkspaceRuleFile]], list[str]]:
    plan: list[tuple[WalEntryRecord, RenderedWorkspaceRuleFile]] = []
    unchanged: list[str] = []
    for item in rendered_files:
        rec, is_same = _snapshot_preimage(root_fd, root_dev, item)
        if is_same or rec is None:
            unchanged.append(str(item.rel_path))
        else:
            plan.append((rec, item))
    return plan, unchanged


def _stage_plan_files(
    stage_fd: int,
    plan: Sequence[tuple[WalEntryRecord, RenderedWorkspaceRuleFile]],
    hooks: WalFaultHooks,
) -> list[tuple[WalEntryRecord, str]]:
    staged_pairs: list[tuple[WalEntryRecord, str]] = []
    for idx, (rec, item) in enumerate(plan):
        staged_name = f"s{idx}-{secrets.token_hex(6)}.tmp"
        write_temp_and_fsync(
            stage_fd,
            staged_name,
            item.content.encode("utf-8"),
            WORKSPACE_RULE_FILE_MODE,
            f"staged_fd:{rec.rel_path}",
            hooks,
        )
        staged_pairs.append((rec, staged_name))
    return staged_pairs


def _stage_and_commit_under_lock(
    root_fd: int,
    root_dev: int,
    state_fd: int,
    stage_fd: int,
    rendered_files: Sequence[RenderedWorkspaceRuleFile],
    hooks: WalFaultHooks,
) -> WalApplyResult:
    recovered = recover_unresolved_journal(root_fd, root_dev, state_fd, stage_fd, hooks)
    _cleanup_stage_dir(stage_fd)
    plan, unchanged = _build_wal_plan(root_fd, root_dev, rendered_files)
    if not plan:
        return WalApplyResult(written=(), unchanged=tuple(unchanged), recovered_journal=recovered)
    staged_pairs = _stage_plan_files(stage_fd, plan, hooks)
    publish_journal(state_fd, [rec for rec, _ in staged_pairs], hooks)
    committed: list[WalEntryRecord] = []
    try:
        _commit_staged_entries(root_fd, root_dev, stage_fd, staged_pairs, hooks, committed)
    except DomainError:
        recover_journal_entries(root_fd, root_dev, stage_fd, tuple(committed), hooks)
        os.unlink(JOURNAL_FILE_NAME, dir_fd=state_fd)
        fsync_labeled(state_fd, "state_dir_fd:rollback_unlink", hooks)
        _cleanup_stage_dir(stage_fd)
        raise
    os.unlink(JOURNAL_FILE_NAME, dir_fd=state_fd)
    if hooks.before_journal_unlink_fsync is not None:
        hooks.before_journal_unlink_fsync()
    fsync_labeled(state_fd, "state_dir_fd:unlink", hooks)
    if hooks.after_journal_unlink_fsync is not None:
        hooks.after_journal_unlink_fsync()
    _cleanup_stage_dir(stage_fd)
    return WalApplyResult(
        written=tuple(rec.rel_path for rec, _ in staged_pairs),
        unchanged=tuple(unchanged),
        recovered_journal=recovered,
    )


def apply_workspace_rules_transaction(
    root_fd: int,
    root_dev: int,
    rendered_files: Sequence[RenderedWorkspaceRuleFile],
    *,
    fault_hooks: WalFaultHooks | None = None,
) -> WalApplyResult:
    """Serialize via flock, sync parent dir, publish WAL journal, revalidate, rename, and commit."""
    hooks = WalFaultHooks() if fault_hooks is None else fault_hooks
    state_fd = open_private_subdir(
        root_fd, root_dev, STATE_DIR_NAME, hooks=hooks, trigger_mkdir_hook=True
    )
    lock_fd: int | None = None
    stage_fd: int | None = None
    try:
        lock_fd = acquire_state_writer_lock(state_fd, root_dev)
        # Unconditional parent fsync under writer lock closes Creator A mkdir->crash gap (R5-H1).
        fsync_labeled(root_fd, "state_dir_parent_fd", hooks)
        if hooks.after_parent_fsync is not None:
            hooks.after_parent_fsync()
        stage_fd = open_private_subdir(state_fd, root_dev, STAGE_DIR_NAME, hooks=hooks)
        return _stage_and_commit_under_lock(
            root_fd, root_dev, state_fd, stage_fd, rendered_files, hooks
        )
    finally:
        if stage_fd is not None:
            os.close(stage_fd)
        if lock_fd is not None:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            finally:
                os.close(lock_fd)
        os.close(state_fd)


__all__ = [
    "WalApplyResult",
    "WalEntryRecord",
    "WalFaultHooks",
    "apply_workspace_rules_transaction",
    "recover_unresolved_journal",
]
