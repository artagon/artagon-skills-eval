"""Idempotent write-ahead journal recovery rollback for workspace rules."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import stat
from collections.abc import Mapping
from typing import cast

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.shell._fs_ops import READ_OPEN_FLAGS, map_os_error
from artagon_agent_gen.shell.templates._workspace_rules_inventory import (
    read_regular_file_bytes_confined,
)
from artagon_agent_gen.shell.templates._workspace_rules_wal_io import (
    JOURNAL_FILE_NAME,
    WalEntryRecord,
    WalFaultHooks,
    fsync_labeled,
    open_allowlisted_dir_writable,
    write_temp_and_fsync,
)


def _journal_io_error(message: str) -> DomainError:
    return DomainError(
        message, exit_code=ExitCode.IO_CONFIG, reason_code=ReasonCode.IO_CONFIG_ERROR
    )


def _decode_wal_record(item: Mapping[str, object]) -> WalEntryRecord:
    return WalEntryRecord(
        rel_path=str(item["rel_path"]),
        target_dir=str(item["target_dir"]),
        leaf_name=str(item["leaf_name"]),
        expected_post_sha256=str(item["expected_post_sha256"]),
        expected_mode=int(cast("int", item["expected_mode"])),
        absent=bool(item["absent"]),
        preimage_bytes_b64=cast("str | None", item.get("preimage_bytes_b64")),
        preimage_sha256=cast("str | None", item.get("preimage_sha256")),
        preimage_mode=cast("int | None", item.get("preimage_mode")),
        preimage_dev=cast("int | None", item.get("preimage_dev")),
        preimage_ino=cast("int | None", item.get("preimage_ino")),
    )


def parse_journal_entries(raw: bytes) -> tuple[WalEntryRecord, ...]:
    """Parse and validate serialized WAL journal bytes."""
    try:
        doc = cast("dict[str, object]", json.loads(raw.decode("utf-8")))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _journal_io_error("Corrupt workspace rules recovery journal") from exc
    raw_entries = doc.get("entries")
    if doc.get("version") != 1 or not isinstance(raw_entries, list):
        raise _journal_io_error("Unsupported workspace rules recovery journal schema")
    return tuple(_decode_wal_record(item) for item in cast("list[dict[str, object]]", raw_entries))


def _recover_absent_entry(
    dir_fd: int,
    entry: WalEntryRecord,
    raw: bytes | None,
    st: os.stat_result | None,
    err: object,
    hooks: WalFaultHooks,
) -> None:
    if raw is None and st is None:
        return
    if err is not None or raw is None or st is None:
        raise DomainError(
            f"Refusing recovery overwrite on unexpected entry {entry.rel_path}",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.CAS_CONFLICT,
        )
    actual_sha = hashlib.sha256(raw).hexdigest()
    if actual_sha != entry.expected_post_sha256 or stat.S_IMODE(st.st_mode) != entry.expected_mode:
        raise DomainError(
            f"Refusing recovery removal after intervening edit/mode change on {entry.rel_path}",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.CAS_CONFLICT,
        )
    os.unlink(entry.leaf_name, dir_fd=dir_fd)
    fsync_labeled(dir_fd, f"recover_unlink_dir:{entry.target_dir}", hooks)


def _check_existing_recovery_state(
    entry: WalEntryRecord,
    raw: bytes | None,
    st: os.stat_result | None,
    err: object,
) -> bool:
    """Return True if already rolled back to verified preimage; raise on intervening edit."""
    if raw is not None and st is not None:
        actual_sha = hashlib.sha256(raw).hexdigest()
        actual_mode = stat.S_IMODE(st.st_mode)
        if actual_sha == entry.preimage_sha256 and actual_mode == entry.preimage_mode:
            return True
        if actual_sha != entry.expected_post_sha256 or actual_mode != entry.expected_mode:
            raise DomainError(
                f"Refusing recovery overwrite after intervening edit/mode change: {entry.rel_path}",
                exit_code=ExitCode.IO_CONFIG,
                reason_code=ReasonCode.CAS_CONFLICT,
            )
    elif err is not None and st is not None:
        raise DomainError(
            f"Refusing recovery on non-regular destination {entry.rel_path}",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.CAS_CONFLICT,
        )
    return False


def _recover_existing_entry(
    dir_fd: int,
    stage_fd: int,
    entry: WalEntryRecord,
    raw: bytes | None,
    st: os.stat_result | None,
    err: object,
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
    if _check_existing_recovery_state(entry, raw, st, err):
        return
    pre_bytes = base64.b64decode(entry.preimage_bytes_b64.encode("ascii"))
    if hashlib.sha256(pre_bytes).hexdigest() != entry.preimage_sha256:
        raise DomainError(
            f"Corrupt recovery preimage digest for {entry.rel_path}",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.IO_CONFIG_ERROR,
        )
    tmp_name = f"rec-{secrets.token_hex(8)}.tmp"
    write_temp_and_fsync(stage_fd, tmp_name, pre_bytes, entry.preimage_mode, "recover_stage", hooks)
    os.rename(tmp_name, entry.leaf_name, src_dir_fd=stage_fd, dst_dir_fd=dir_fd)
    fsync_labeled(dir_fd, f"recover_dir:{entry.target_dir}", hooks)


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
            _recover_existing_entry(dir_fd, stage_fd, entry, raw, st, err, hooks)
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
    try:
        jfd = os.open(JOURNAL_FILE_NAME, READ_OPEN_FLAGS, dir_fd=state_fd)
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise map_os_error(exc, JOURNAL_FILE_NAME) from exc
    try:
        chunks: list[bytes] = []
        while True:
            chunk = os.read(jfd, 65_536)
            if not chunk:
                break
            chunks.append(chunk)
    finally:
        os.close(jfd)
    entries = parse_journal_entries(b"".join(chunks))
    recover_journal_entries(root_fd, root_dev, stage_fd, entries, hooks)
    os.unlink(JOURNAL_FILE_NAME, dir_fd=state_fd)
    fsync_labeled(state_fd, "state_dir_fd:recover_unlink", hooks)
    return True
