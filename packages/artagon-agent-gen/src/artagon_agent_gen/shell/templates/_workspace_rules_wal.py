"""Transactional write-ahead commit orchestration for workspace rules."""

from __future__ import annotations

import base64
import fcntl
import hashlib
import os
import secrets
import stat
from collections.abc import Sequence
from dataclasses import dataclass, replace

from artagon_agent_gen.domain.config.drift import DriftKind
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.templates.workspace_rules import RenderedWorkspaceRuleFile
from artagon_agent_gen.shell._fs_ops import map_os_error
from artagon_agent_gen.shell.templates._workspace_rules_inventory import (
    WORKSPACE_RULE_FILE_MODE,
    open_allowlisted_dir_readonly,
    read_regular_file_bytes_confined,
)
from artagon_agent_gen.shell.templates._workspace_rules_wal_io import (
    JOURNAL_TMP_NAME,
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
    cleanup_stage_dir,
    recover_journal_entries,
    recover_unresolved_journal,
    retire_journal_file,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class WalApplyResult:
    """Outcome of one transactional workspace rules compile."""

    written: tuple[str, ...]
    unchanged: tuple[str, ...]
    recovered_journal: bool


def _make_entry(
    item: RenderedWorkspaceRuleFile,
    leaf: str,
    *,
    absent: bool,
    raw: bytes | None = None,
    st: os.stat_result | None = None,
) -> WalEntryRecord:
    return WalEntryRecord(
        rel_path=str(item.rel_path),
        target_dir=item.target_dir,
        leaf_name=leaf,
        expected_post_sha256=str(item.sha256),
        expected_mode=WORKSPACE_RULE_FILE_MODE,
        staged_dev=0,
        staged_ino=0,
        absent=absent,
        preimage_bytes_b64=None if raw is None else base64.b64encode(raw).decode("ascii"),
        preimage_sha256=None if raw is None else hashlib.sha256(raw).hexdigest(),
        preimage_mode=None if st is None else stat.S_IMODE(st.st_mode),
        preimage_dev=None if st is None else st.st_dev,
        preimage_ino=None if st is None else st.st_ino,
    )


def _snapshot_preimage(
    root_fd: int, root_dev: int, item: RenderedWorkspaceRuleFile
) -> tuple[WalEntryRecord | None, bool]:
    leaf = str(item.rel_path).rsplit("/", 1)[1]
    dir_fd, dir_drift = open_allowlisted_dir_readonly(root_fd, root_dev, item.target_dir)
    if dir_fd is None:
        if dir_drift is not None and dir_drift is not DriftKind.MISSING:
            raise DomainError(
                f"Refusing compile into unsafe target directory {item.target_dir}",
                exit_code=ExitCode.PATH_SAFETY,
                reason_code=ReasonCode.SYMLINK_REJECTED,
            )
        return _make_entry(item, leaf, absent=True), False
    try:
        raw, st, err = read_regular_file_bytes_confined(dir_fd, root_dev, leaf)
    finally:
        os.close(dir_fd)
    if err is DriftKind.MISSING:
        return _make_entry(item, leaf, absent=True), False
    if err is not None or raw is None or st is None:
        raise DomainError(
            f"Refusing compile over symlink, special file, or hardlink: {item.rel_path}",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
        )
    if (
        hashlib.sha256(raw).hexdigest() == str(item.sha256)
        and stat.S_IMODE(st.st_mode) == WORKSPACE_RULE_FILE_MODE
    ):
        return None, True
    return _make_entry(item, leaf, absent=False, raw=raw, st=st), False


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
    changed = (
        err is not None
        or raw is None
        or st is None
        or st.st_dev != entry.preimage_dev
        or st.st_ino != entry.preimage_ino
        or stat.S_IMODE(st.st_mode) != entry.preimage_mode
        or hashlib.sha256(raw).hexdigest() != entry.preimage_sha256
    )
    if changed:
        raise DomainError(
            f"Intervening edit, removal, inode swap, or mode change before rename: {entry.rel_path}",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.CAS_CONFLICT,
        )


def _rename_one_staged_entry(
    dir_fd: int,
    root_dev: int,
    stage_fd: int,
    entry: WalEntryRecord,
    staged_name: str,
    hooks: WalFaultHooks,
) -> None:
    if hooks.before_destination_rename is not None:
        hooks.before_destination_rename(entry.rel_path)
    _revalidate_before_rename(dir_fd, root_dev, entry)
    try:
        os.rename(staged_name, entry.leaf_name, src_dir_fd=stage_fd, dst_dir_fd=dir_fd)
    except OSError as exc:
        raise map_os_error(exc, entry.rel_path) from exc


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
            _rename_one_staged_entry(dir_fd, root_dev, stage_fd, entry, staged_name, hooks)
            committed_out.append(entry)
            if hooks.after_destination_rename is not None:
                hooks.after_destination_rename(entry.rel_path)
        for target_dir, dir_fd in sorted(target_fds.items()):
            try:
                fsync_labeled(dir_fd, f"target_dir_fd:{target_dir}", hooks)
            except OSError as exc:
                raise map_os_error(exc, target_dir) from exc
    finally:
        for dir_fd in target_fds.values():
            os.close(dir_fd)


def _build_wal_plan(
    root_fd: int, root_dev: int, rendered_files: Sequence[RenderedWorkspaceRuleFile]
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
        staged_dev, staged_ino = write_temp_and_fsync(
            stage_fd,
            staged_name,
            item.content.encode("utf-8"),
            WORKSPACE_RULE_FILE_MODE,
            f"staged_fd:{rec.rel_path}",
            hooks,
        )
        staged_pairs.append(
            (replace(rec, staged_dev=staged_dev, staged_ino=staged_ino), staged_name)
        )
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
    cleanup_stage_dir(stage_fd)
    unlink_if_present(state_fd, JOURNAL_TMP_NAME)
    plan, unchanged = _build_wal_plan(root_fd, root_dev, rendered_files)
    if not plan:
        # Seal any prior interrupted journal unlink or orphan journal.tmp removal before returning.
        fsync_labeled(state_fd, "state_dir_fd:unchanged_barrier", hooks)
        return WalApplyResult(written=(), unchanged=tuple(unchanged), recovered_journal=recovered)
    staged_pairs = _stage_plan_files(stage_fd, plan, hooks)
    publish_journal(state_fd, [rec for rec, _ in staged_pairs], hooks)
    committed: list[WalEntryRecord] = []
    try:
        _commit_staged_entries(root_fd, root_dev, stage_fd, staged_pairs, hooks, committed)
    except DomainError:
        recover_journal_entries(root_fd, root_dev, stage_fd, tuple(committed), hooks)
        retire_journal_file(state_fd, "state_dir_fd:rollback_unlink", hooks, fire_hooks=False)
        cleanup_stage_dir(stage_fd)
        raise
    retire_journal_file(state_fd, "state_dir_fd:unlink", hooks, fire_hooks=True)
    cleanup_stage_dir(stage_fd)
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
