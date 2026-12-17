"""Confined CAS write paths: single-entry write and locked two-phase batch writes.

Batch protocol (WP6): take the off-worktree root lock, verify **every** entry's CAS
precondition before the first byte is written, then commit each entry. Absent
targets are created with ``linkat`` (EEXIST => ``5/cas_conflict``) so a concurrent
creator is never clobbered; existing targets use lock-verified ``os.replace`` +
parent ``fsync``.
"""

from __future__ import annotations

import hashlib
import os
import stat
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.primitives import FileMode, RawSha256Hex, SafeRelPath
from artagon_agent_gen.ports.filesystem import ExistingFileSnapshot, PinnedRootId, WriteEntry
from artagon_agent_gen.shell._fs_io import (
    compute_effective_mode,
    read_leaf_snapshot,
    stage_and_link_leaf,
    stage_and_replace_leaf,
    verify_cas_snapshot,
)
from artagon_agent_gen.shell._fs_locks import root_write_lock
from artagon_agent_gen.shell._fs_ops import descend_dir, validate_rel_path_or_raise
from artagon_agent_gen.shell._fs_roots import DirFdConfinedRoot, verify_pinned_writable
from artagon_agent_gen.shims.paths import collision_key


def assert_no_path_collisions(
    targets: Sequence[tuple[PinnedRootId, SafeRelPath]],
) -> None:
    """Reject APFS casefold, NFC/NFD, or aliased-root physical path collisions."""
    seen: set[tuple[int, int, str]] = set()
    for root_id, rel_path in targets:
        clean = validate_rel_path_or_raise(str(rel_path))
        key = collision_key(root_id.dev, root_id.ino, str(clean))
        if key in seen:
            raise DomainError(
                "Physical path collision detected under pinned root",
                exit_code=ExitCode.PATH_SAFETY,
                reason_code=ReasonCode.PATH_COLLISION,
            )
        seen.add(key)


@dataclass(frozen=True, slots=True, kw_only=True)
class WriteOptions:
    """Per-call write knobs shared by single and batch CAS writes."""

    max_read_bytes: int
    max_mode: FileMode | None = None
    preserve_existing_mode: bool = True
    link_absent: bool = True


def _split(entry: WriteEntry) -> tuple[SafeRelPath, tuple[str, ...]]:
    clean = validate_rel_path_or_raise(str(entry.rel_path))
    return clean, tuple(str(clean).split("/"))


def _current_snapshot(
    pinned: DirFdConfinedRoot,
    entry: WriteEntry,
    max_read_bytes: int,
) -> ExistingFileSnapshot:
    clean, parts = _split(entry)
    parent_fd = descend_dir(pinned.require_fd(), pinned.root_id.dev, parts[:-1], create=False)
    if parent_fd is None:
        return ExistingFileSnapshot(rel_path=clean, exists=False)
    try:
        return read_leaf_snapshot(
            parent_fd, pinned.root_id.dev, clean, parts[-1], max_bytes=max_read_bytes
        )
    finally:
        os.close(parent_fd)


def verify_batch_preconditions(
    pinned: DirFdConfinedRoot,
    entries: Sequence[WriteEntry],
    *,
    max_read_bytes: int,
) -> None:
    """Phase 1: reject collisions and verify every entry's CAS expectation before any write."""
    assert_no_path_collisions([(pinned.root_id, entry.rel_path) for entry in entries])
    for entry in entries:
        verify_cas_snapshot(
            entry.expected_snapshot,
            _current_snapshot(pinned, entry, max_read_bytes),
        )


def _open_parent_for_write(
    pinned: DirFdConfinedRoot,
    parts: tuple[str, ...],
    max_mode: FileMode | None,
) -> int:
    dir_mode = 0o700 if (max_mode is not None and (max_mode & 0o077) == 0) else 0o755
    parent_fd = descend_dir(
        pinned.require_fd(), pinned.root_id.dev, parts[:-1], create=True, dir_mode=dir_mode
    )
    if parent_fd is None:
        raise DomainError(
            "Failed to open parent directory for atomic write",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.IO_CONFIG_ERROR,
        )
    return parent_fd


def _commit_leaf(
    pinned: DirFdConfinedRoot,
    parent_fd: int,
    entry: WriteEntry,
    leaf_name: str,
    opts: WriteOptions,
) -> tuple[SafeRelPath, os.stat_result]:
    clean = validate_rel_path_or_raise(str(entry.rel_path))
    current = read_leaf_snapshot(
        parent_fd, pinned.root_id.dev, clean, leaf_name, max_bytes=opts.max_read_bytes
    )
    verify_cas_snapshot(entry.expected_snapshot, current)
    mode = compute_effective_mode(
        entry.mode, current.mode, opts.max_mode, opts.preserve_existing_mode
    )
    commit = (
        stage_and_link_leaf if opts.link_absent and not current.exists else stage_and_replace_leaf
    )
    st_new = commit(
        parent_fd,
        leaf_name,
        entry.payload,
        mode,
        verify_root=lambda: verify_pinned_writable(pinned),
    )
    return clean, st_new


def write_one(
    pinned: DirFdConfinedRoot,
    entry: WriteEntry,
    opts: WriteOptions,
) -> ExistingFileSnapshot:
    """Atomically stage and commit one confined regular file with CAS and mode clamping."""
    _, parts = _split(entry)
    parent_fd = _open_parent_for_write(pinned, parts, opts.max_mode)
    try:
        clean, st_new = _commit_leaf(pinned, parent_fd, entry, parts[-1], opts)
    finally:
        os.close(parent_fd)
    return ExistingFileSnapshot(
        rel_path=clean,
        exists=True,
        content=entry.payload,
        sha256=RawSha256Hex(hashlib.sha256(entry.payload).hexdigest()),
        mode=stat.S_IMODE(st_new.st_mode),
        ino=st_new.st_ino,
        mtime_ns=st_new.st_mtime_ns,
    )


def write_batch(
    pinned: DirFdConfinedRoot,
    entries: Sequence[WriteEntry],
    opts: WriteOptions,
    *,
    lock_env: Mapping[str, str] | None = None,
) -> tuple[ExistingFileSnapshot, ...]:
    """Locked two-phase batch: pre-verify all CAS preconditions, then write each entry."""
    batch_opts = WriteOptions(
        max_read_bytes=opts.max_read_bytes,
        max_mode=opts.max_mode,
        preserve_existing_mode=opts.preserve_existing_mode,
        link_absent=True,
    )
    with root_write_lock(pinned.root_id, env=lock_env):
        verify_pinned_writable(pinned)
        verify_batch_preconditions(pinned, entries, max_read_bytes=opts.max_read_bytes)
        return tuple(write_one(pinned, entry, batch_opts) for entry in entries)


__all__ = [
    "WriteOptions",
    "assert_no_path_collisions",
    "verify_batch_preconditions",
    "write_batch",
    "write_one",
]
