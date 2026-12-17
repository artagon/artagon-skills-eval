"""Single-pinned dir_fd confined filesystem adapter with CAS and mode clamping."""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from artagon_agent_gen.domain.primitives import FileMode, SafeRelPath
from artagon_agent_gen.ports.filesystem import (
    ConfinedRoot,
    ExistingFileSnapshot,
    PinnedRootId,
    WriteEntry,
)
from artagon_agent_gen.shell._fs_io import DEFAULT_MAX_READ_BYTES, read_leaf_snapshot
from artagon_agent_gen.shell._fs_ops import (
    descend_dir,
    open_root_dirfd,
    validate_rel_path_or_raise,
)
from artagon_agent_gen.shell._fs_roots import (
    DirFdConfinedRoot,
    DirFdWriteRoot,
    fstat_dir_or_raise,
    require_pinned_root,
)
from artagon_agent_gen.shell._fs_walk import (
    SkippedEntry,
    WalkMode,
    WalkReport,
    legacy_listing,
    walk_regular_files,
)
from artagon_agent_gen.shell._fs_write import (
    WriteOptions,
    assert_no_path_collisions,
    verify_batch_preconditions,
    write_batch,
    write_one,
)


@dataclass(frozen=True, slots=True)
class DirFdFilesystemAdapter:
    """Confined dir_fd implementation of FilesystemPort with CAS and mode clamping."""

    max_read_bytes: int = DEFAULT_MAX_READ_BYTES

    def open_root(self, path: Path, *, writable: bool = False) -> DirFdConfinedRoot:
        """Open a single dir_fd-pinned root via O_DIRECTORY|O_NOFOLLOW ancestor descent."""
        root_fd, canon_root = open_root_dirfd(path)
        try:
            st = fstat_dir_or_raise(root_fd)
        except BaseException:
            os.close(root_fd)
            raise
        root_id = PinnedRootId(dev=st.st_dev, ino=st.st_ino, canonical_root=str(canon_root))
        if writable:
            return DirFdWriteRoot(root_id=root_id, dir_fd=root_fd)
        return DirFdConfinedRoot(root_id=root_id, dir_fd=root_fd)

    def read_regular_snapshot(
        self,
        root: ConfinedRoot,
        rel_path: SafeRelPath,
    ) -> ExistingFileSnapshot:
        """Read a regular file snapshot via pinned dir_fd refusing symlinks, FIFOs, and hardlinks."""
        pinned = require_pinned_root(root, require_writable=False)
        clean = validate_rel_path_or_raise(str(rel_path))
        parts = tuple(str(clean).split("/"))
        parent_fd = descend_dir(pinned.require_fd(), pinned.root_id.dev, parts[:-1], create=False)
        if parent_fd is None:
            return ExistingFileSnapshot(rel_path=clean, exists=False)
        try:
            return read_leaf_snapshot(
                parent_fd,
                pinned.root_id.dev,
                clean,
                parts[-1],
                max_bytes=self.max_read_bytes,
            )
        finally:
            os.close(parent_fd)

    def write_atomic_cas(
        self,
        root: ConfinedRoot,
        entry: WriteEntry,
        *,
        max_mode: FileMode | None = None,
        preserve_existing_mode: bool = True,
    ) -> ExistingFileSnapshot:
        """Atomically stage and replace a confined regular file with CAS and mode clamping."""
        pinned = require_pinned_root(root, require_writable=True)
        opts = WriteOptions(
            max_read_bytes=self.max_read_bytes,
            max_mode=max_mode,
            preserve_existing_mode=preserve_existing_mode,
        )
        return write_one(pinned, entry, opts)

    def verify_batch_preconditions(
        self,
        root: ConfinedRoot,
        entries: Sequence[WriteEntry],
    ) -> None:
        """Verify every entry's CAS expectation (and path uniqueness) without writing."""
        pinned = require_pinned_root(root, require_writable=False)
        verify_batch_preconditions(pinned, entries, max_read_bytes=self.max_read_bytes)

    def write_batch_atomic_cas(
        self,
        root: ConfinedRoot,
        entries: Sequence[WriteEntry],
        *,
        max_mode: FileMode | None = None,
        preserve_existing_mode: bool = True,
        lock_env: Mapping[str, str] | None = None,
    ) -> tuple[ExistingFileSnapshot, ...]:
        """Lock the root, pre-verify every CAS precondition, then write all entries."""
        pinned = require_pinned_root(root, require_writable=True)
        opts = WriteOptions(
            max_read_bytes=self.max_read_bytes,
            max_mode=max_mode,
            preserve_existing_mode=preserve_existing_mode,
        )
        return write_batch(pinned, entries, opts, lock_env=lock_env)

    def walk_report(
        self,
        root: ConfinedRoot,
        rel_dir: SafeRelPath | None = None,
        mode: WalkMode = "report",
    ) -> WalkReport:
        """Walk regular files under root/rel_dir, reporting or rejecting special entries."""
        pinned = require_pinned_root(root, require_writable=False)
        prefix = ""
        if rel_dir is None:
            start_fd = os.dup(pinned.require_fd())
        else:
            clean_dir = validate_rel_path_or_raise(str(rel_dir))
            prefix = str(clean_dir)
            opened = descend_dir(
                pinned.require_fd(), pinned.root_id.dev, tuple(prefix.split("/")), create=False
            )
            if opened is None:
                return WalkReport()
            start_fd = opened
        try:
            return walk_regular_files(start_fd, pinned.root_id.dev, prefix, mode=mode)
        finally:
            os.close(start_fd)

    def list_regular_files(
        self,
        root: ConfinedRoot,
        rel_dir: SafeRelPath | None = None,
    ) -> tuple[SafeRelPath, ...]:
        """List sorted regular files confined under root or rel_dir, refusing symlinks."""
        return legacy_listing(self.walk_report(root, rel_dir, "report"))

    def close_root(self, root: ConfinedRoot) -> None:
        """Close an open DirFdConfinedRoot handle."""
        if isinstance(root, DirFdConfinedRoot):
            root.close()


__all__ = [
    "DirFdConfinedRoot",
    "DirFdFilesystemAdapter",
    "DirFdWriteRoot",
    "SkippedEntry",
    "WalkMode",
    "WalkReport",
    "assert_no_path_collisions",
]
