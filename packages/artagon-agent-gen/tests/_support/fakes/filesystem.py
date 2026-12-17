"""In-memory FilesystemPort fake supporting symlinks, FIFOs, hardlinks, CAS, and fault injection."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.primitives import (
    FileMode,
    RawSafeRelPath,
    RawSha256Hex,
    SafeRelPath,
)
from artagon_agent_gen.ports.filesystem import (
    ConfinedRoot,
    ExistingFileSnapshot,
    PinnedRootId,
    WriteEntry,
)
from artagon_agent_gen.shims.paths import collision_key, validate_safe_rel_path

type VirtualEntryKind = Literal["file", "symlink", "fifo", "dir"]


@dataclass
class _VirtualNode:
    kind: VirtualEntryKind
    content: bytes = b""
    mode: FileMode = 0o644
    ino: int = 1
    mtime_ns: int = 1
    nlink: int = 1
    target: str = ""


@dataclass
class InMemoryConfinedRoot:
    """In-memory ConfinedRoot handle tracking open/closed state and root identity."""

    _root_id: PinnedRootId
    _writable: bool
    _closed: bool = False

    @property
    def root_id(self) -> PinnedRootId:
        return self._root_id

    @property
    def writable(self) -> bool:
        return self._writable

    @property
    def is_closed(self) -> bool:
        return self._closed


@dataclass
class InMemoryFilesystemFake:
    """Deterministic in-memory FilesystemPort fake with adversarial fault injection."""

    case_insensitive: bool = False
    _next_ino: int = 100
    _next_mtime_ns: int = 1_000_000
    _write_attempts: int = 0
    _roots: dict[str, PinnedRootId] = field(default_factory=dict)
    _symlink_roots: set[str] = field(default_factory=set)
    _nodes: dict[str, dict[str, _VirtualNode]] = field(default_factory=dict)
    _short_write_paths: set[str] = field(default_factory=set)
    _fail_on_write_index: int | None = None

    def _alloc_ino(self) -> int:
        self._next_ino += 1
        return self._next_ino

    def _alloc_mtime(self) -> int:
        self._next_mtime_ns += 1000
        return self._next_mtime_ns

    def _norm_root(self, path: Path) -> str:
        return str(path.resolve(strict=False))

    def _lookup_key(self, root_key: str, rel_path: str) -> str:
        if not self.case_insensitive:
            return rel_path
        root_id = self._roots[root_key]
        target_ck = collision_key(root_id.dev, root_id.ino, rel_path)
        bucket = self._nodes.setdefault(root_key, {})
        for existing in bucket:
            if collision_key(root_id.dev, root_id.ino, existing) == target_ck:
                return existing
        return rel_path

    def register_root(self, path: Path, *, dev: int = 1, ino: int | None = None) -> PinnedRootId:
        """Create or return a virtual root directory."""
        key = self._norm_root(path)
        if key not in self._roots:
            self._roots[key] = PinnedRootId(
                dev=dev,
                ino=ino if ino is not None else self._alloc_ino(),
                canonical_root=key,
            )
            self._nodes.setdefault(key, {})
        return self._roots[key]

    def mark_root_symlink(self, path: Path) -> None:
        """Mark a root path as a forbidden symlink."""
        self._symlink_roots.add(self._norm_root(path))

    def add_file(
        self,
        root_path: Path,
        rel_path: str,
        content: bytes,
        *,
        mode: FileMode = 0o644,
        nlink: int = 1,
    ) -> None:
        """Seed a regular file (or hardlinked file when nlink > 1) inside a root."""
        clean = validate_safe_rel_path(rel_path)
        root_id = self.register_root(root_path)
        bucket = self._nodes[root_id.canonical_root]
        bucket[clean] = _VirtualNode(
            kind="file",
            content=content,
            mode=mode,
            ino=self._alloc_ino(),
            mtime_ns=self._alloc_mtime(),
            nlink=nlink,
        )

    def add_symlink(self, root_path: Path, rel_path: str, target: str) -> None:
        """Seed a symlink at rel_path (leaf or intermediate ancestor)."""
        clean = validate_safe_rel_path(rel_path)
        root_id = self.register_root(root_path)
        self._nodes[root_id.canonical_root][clean] = _VirtualNode(
            kind="symlink",
            ino=self._alloc_ino(),
            mtime_ns=self._alloc_mtime(),
            target=target,
        )

    def add_fifo(self, root_path: Path, rel_path: str) -> None:
        """Seed a FIFO special file at rel_path."""
        clean = validate_safe_rel_path(rel_path)
        root_id = self.register_root(root_path)
        self._nodes[root_id.canonical_root][clean] = _VirtualNode(
            kind="fifo",
            ino=self._alloc_ino(),
            mtime_ns=self._alloc_mtime(),
        )

    def add_dir(self, root_path: Path, rel_path: str) -> None:
        """Seed a directory node at rel_path (triggers EISDIR when targeted as a file)."""
        clean = validate_safe_rel_path(rel_path)
        root_id = self.register_root(root_path)
        self._nodes[root_id.canonical_root][clean] = _VirtualNode(
            kind="dir",
            ino=self._alloc_ino(),
            mtime_ns=self._alloc_mtime(),
        )

    def add_hardlink(
        self,
        root_path: Path,
        rel_path: str,
        content: bytes,
        *,
        mode: FileMode = 0o644,
        nlink: int = 2,
    ) -> None:
        """Seed a multi-link hardlinked file (st_nlink > 1)."""
        self.add_file(root_path, rel_path, content, mode=mode, nlink=nlink)

    def inject_short_write(self, rel_path: str) -> None:
        """Force a simulated short-write I/O failure on rel_path."""
        self._short_write_paths.add(validate_safe_rel_path(rel_path))

    def inject_fail_on_write_index(self, one_based_index: int | None) -> None:
        """Force an I/O error on the Nth write_atomic_cas call (e.g. file #2)."""
        self._fail_on_write_index = one_based_index

    def _require_open_root(self, root: ConfinedRoot, *, require_writable: bool = False) -> str:
        if root.is_closed:
            raise DomainError(
                "Confined root handle is closed",
                exit_code=ExitCode.IO_CONFIG,
                reason_code=ReasonCode.IO_CONFIG_ERROR,
            )
        if require_writable and not root.writable:
            raise DomainError(
                "Confined root handle is read-only",
                exit_code=ExitCode.IO_CONFIG,
                reason_code=ReasonCode.IO_CONFIG_ERROR,
            )
        return root.root_id.canonical_root

    def _validate_clean_path(self, rel_path: str) -> SafeRelPath:
        try:
            return RawSafeRelPath(validate_safe_rel_path(rel_path))
        except ValueError as exc:
            raise DomainError(
                "Invalid relative path",
                exit_code=ExitCode.PATH_SAFETY,
                reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
            ) from exc

    def _check_ancestors(self, root_key: str, rel_path: str) -> None:
        parts = rel_path.split("/")
        bucket = self._nodes.get(root_key, {})
        for idx in range(1, len(parts)):
            prefix = "/".join(parts[:idx])
            key = self._lookup_key(root_key, prefix)
            node = bucket.get(key)
            if node is None:
                continue
            if node.kind == "symlink":
                raise DomainError(
                    "Symlink ancestor component is forbidden",
                    exit_code=ExitCode.PATH_SAFETY,
                    reason_code=ReasonCode.SYMLINK_REJECTED,
                )
            if node.kind != "dir":
                raise DomainError(
                    "Non-directory ancestor component is forbidden",
                    exit_code=ExitCode.PATH_SAFETY,
                    reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
                )

    def _check_leaf_safety(self, node: _VirtualNode) -> None:
        if node.kind == "symlink":
            raise DomainError(
                "Symlink target is forbidden",
                exit_code=ExitCode.PATH_SAFETY,
                reason_code=ReasonCode.SYMLINK_REJECTED,
            )
        if node.kind in ("fifo", "dir"):
            raise DomainError(
                "Special file or directory target is forbidden",
                exit_code=ExitCode.PATH_SAFETY,
                reason_code=ReasonCode.SPECIAL_FILE_REJECTED,
            )
        if node.nlink > 1:
            raise DomainError(
                "Hardlinked file (st_nlink > 1) is forbidden",
                exit_code=ExitCode.PATH_SAFETY,
                reason_code=ReasonCode.HARDLINK_REJECTED,
            )

    def _snapshot_from_node(self, rel: SafeRelPath, node: _VirtualNode) -> ExistingFileSnapshot:
        digest = RawSha256Hex(hashlib.sha256(node.content).hexdigest())
        return ExistingFileSnapshot(
            rel_path=rel,
            exists=True,
            content=node.content,
            sha256=digest,
            mode=node.mode,
            ino=node.ino,
            mtime_ns=node.mtime_ns,
        )

    def open_root(self, path: Path, *, writable: bool = False) -> InMemoryConfinedRoot:
        """Open a confined root handle over a registered virtual directory."""
        key = self._norm_root(path)
        if key in self._symlink_roots:
            raise DomainError(
                "Root path contains a forbidden symlink",
                exit_code=ExitCode.PATH_SAFETY,
                reason_code=ReasonCode.SYMLINK_REJECTED,
            )
        root_id = self.register_root(path)
        return InMemoryConfinedRoot(_root_id=root_id, _writable=writable)

    def read_regular_snapshot(
        self,
        root: ConfinedRoot,
        rel_path: SafeRelPath,
    ) -> ExistingFileSnapshot:
        """Read a confined regular file snapshot, rejecting symlinks, FIFOs, dirs, and hardlinks."""
        root_key = self._require_open_root(root)
        clean = self._validate_clean_path(rel_path)
        self._check_ancestors(root_key, clean)
        actual_key = self._lookup_key(root_key, clean)
        node = self._nodes.get(root_key, {}).get(actual_key)
        if node is None:
            return ExistingFileSnapshot(rel_path=clean, exists=False)
        self._check_leaf_safety(node)
        return self._snapshot_from_node(clean, node)

    def _verify_cas(
        self,
        expected: ExistingFileSnapshot | None,
        current: _VirtualNode | None,
    ) -> None:
        if expected is None:
            return
        if not expected.exists:
            if current is not None:
                raise DomainError(
                    "CAS conflict: file was created concurrently",
                    exit_code=ExitCode.IO_CONFIG,
                    reason_code=ReasonCode.CAS_CONFLICT,
                )
            return
        if current is None:
            raise DomainError(
                "CAS conflict: file was removed concurrently",
                exit_code=ExitCode.IO_CONFIG,
                reason_code=ReasonCode.CAS_CONFLICT,
            )
        cur_sha = hashlib.sha256(current.content).hexdigest()
        if (
            cur_sha != expected.sha256
            or current.ino != expected.ino
            or current.mtime_ns != expected.mtime_ns
        ):
            raise DomainError(
                "CAS conflict: file changed since snapshot",
                exit_code=ExitCode.IO_CONFIG,
                reason_code=ReasonCode.CAS_CONFLICT,
            )

    def _check_fault_injection(self, clean: str) -> None:
        self._write_attempts += 1
        if clean in self._short_write_paths:
            raise DomainError(
                "Simulated short write fault",
                exit_code=ExitCode.IO_CONFIG,
                reason_code=ReasonCode.IO_CONFIG_ERROR,
            )
        if (
            self._fail_on_write_index is not None
            and self._write_attempts == self._fail_on_write_index
        ):
            raise DomainError(
                "Simulated indexed write failure",
                exit_code=ExitCode.IO_CONFIG,
                reason_code=ReasonCode.IO_CONFIG_ERROR,
            )

    def write_atomic_cas(
        self,
        root: ConfinedRoot,
        entry: WriteEntry,
    ) -> ExistingFileSnapshot:
        """Atomically replace a regular file with CAS and fault-injection support."""
        root_key = self._require_open_root(root, require_writable=True)
        clean = self._validate_clean_path(entry.rel_path)
        self._check_ancestors(root_key, clean)
        bucket = self._nodes.setdefault(root_key, {})
        actual_key = self._lookup_key(root_key, clean)
        existing = bucket.get(actual_key)
        if existing is not None:
            self._check_leaf_safety(existing)
        self._verify_cas(entry.expected_snapshot, existing)
        self._check_fault_injection(clean)
        new_node = _VirtualNode(
            kind="file",
            content=entry.payload,
            mode=entry.mode,
            ino=self._alloc_ino(),
            mtime_ns=self._alloc_mtime(),
            nlink=1,
        )
        bucket[actual_key] = new_node
        return self._snapshot_from_node(clean, new_node)

    def list_regular_files(
        self,
        root: ConfinedRoot,
        rel_dir: SafeRelPath | None = None,
    ) -> tuple[SafeRelPath, ...]:
        """List sorted regular files under root or rel_dir."""
        root_key = self._require_open_root(root)
        prefix = ""
        if rel_dir is not None:
            clean_dir = self._validate_clean_path(rel_dir)
            self._check_ancestors(root_key, clean_dir)
            dir_node = self._nodes.get(root_key, {}).get(self._lookup_key(root_key, clean_dir))
            if dir_node is not None and dir_node.kind == "symlink":
                raise DomainError(
                    "Symlink directory is forbidden",
                    exit_code=ExitCode.PATH_SAFETY,
                    reason_code=ReasonCode.SYMLINK_REJECTED,
                )
            prefix = f"{clean_dir}/"
        bucket = self._nodes.get(root_key, {})
        found = [
            RawSafeRelPath(path)
            for path, node in bucket.items()
            if node.kind == "file" and node.nlink == 1 and (not prefix or path.startswith(prefix))
        ]
        return tuple(sorted(found))

    def close_root(self, root: ConfinedRoot) -> None:
        """Close an open InMemoryConfinedRoot handle."""
        if isinstance(root, InMemoryConfinedRoot):
            root._closed = True


__all__ = [
    "InMemoryConfinedRoot",
    "InMemoryFilesystemFake",
]
