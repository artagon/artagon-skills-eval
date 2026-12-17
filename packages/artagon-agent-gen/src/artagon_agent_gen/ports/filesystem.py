"""Confined filesystem Protocol ports (ReadRoot/WriteRoot capability split) and CAS DTOs."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from artagon_agent_gen.domain.errors import DomainError
from artagon_agent_gen.domain.primitives import FileMode, SafeRelPath, Sha256Hex
from artagon_agent_gen.domain.result import AgentResult


@dataclass(frozen=True, slots=True, kw_only=True)
class PinnedRootId:
    """Stable device/inode identity for an open confined filesystem root."""

    dev: int
    ino: int
    canonical_root: str


class ReadRoot(Protocol):
    """Opaque read capability over an open dir_fd-pinned filesystem root."""

    @property
    def root_id(self) -> PinnedRootId: ...

    @property
    def writable(self) -> bool: ...

    @property
    def is_closed(self) -> bool: ...


class WriteRoot(ReadRoot, Protocol):
    """Write capability: a ReadRoot statically proven writable (`writable -> Literal[True]`)."""

    @property
    def writable(self) -> Literal[True]: ...


#: v2.1.0 name kept as an alias of the read capability for existing call sites.
type ConfinedRoot = ReadRoot


@dataclass(frozen=True, slots=True, kw_only=True)
class ExistingFileSnapshot:
    """Point-in-time regular-file snapshot used for CAS verification and drift checks."""

    rel_path: SafeRelPath
    exists: bool
    content: bytes | None = None
    sha256: Sha256Hex | None = None
    mode: FileMode | None = None
    ino: int | None = None
    mtime_ns: int | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class WriteEntry:
    """Single confined atomic write request carrying optional CAS expectation."""

    rel_path: SafeRelPath
    payload: bytes
    mode: FileMode = 0o644
    expected_snapshot: ExistingFileSnapshot | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class WriteReport:
    """Structured partial/complete outcome for multi-file plan execution."""

    written: tuple[SafeRelPath, ...] = ()
    unchanged: tuple[SafeRelPath, ...] = ()
    failed_at: SafeRelPath | None = None
    error: DomainError | None = None


class FilesystemPort(Protocol):
    """Confined filesystem port operating exclusively through pinned ConfinedRoot handles."""

    def open_root(self, path: Path, *, writable: bool = False) -> ConfinedRoot: ...

    def read_regular_snapshot(
        self,
        root: ConfinedRoot,
        rel_path: SafeRelPath,
    ) -> ExistingFileSnapshot: ...

    def write_atomic_cas(
        self,
        root: ConfinedRoot,
        entry: WriteEntry,
    ) -> ExistingFileSnapshot: ...

    def list_regular_files(
        self,
        root: ConfinedRoot,
        rel_dir: SafeRelPath | None = None,
    ) -> tuple[SafeRelPath, ...]: ...

    def close_root(self, root: ConfinedRoot) -> None: ...


class ReadFilesystemPort(Protocol):
    """Railway read-only port: every fallible method returns ``AgentResult``."""

    def open_read_root(self, path: Path) -> AgentResult[ReadRoot]: ...

    def read_snapshot(
        self,
        root: ReadRoot,
        rel_path: SafeRelPath,
    ) -> AgentResult[ExistingFileSnapshot]: ...

    def list_files(
        self,
        root: ReadRoot,
        rel_dir: SafeRelPath | None = None,
    ) -> AgentResult[tuple[SafeRelPath, ...]]: ...

    def close_root(self, root: ReadRoot) -> None: ...


class WriteFilesystemPort(ReadFilesystemPort, Protocol):
    """Railway write port: writes statically require a ``WriteRoot`` capability."""

    def open_write_root(self, path: Path) -> AgentResult[WriteRoot]: ...

    def write_cas(
        self,
        root: WriteRoot,
        entry: WriteEntry,
    ) -> AgentResult[ExistingFileSnapshot]: ...


__all__ = [
    "ConfinedRoot",
    "ExistingFileSnapshot",
    "FilesystemPort",
    "PinnedRootId",
    "ReadFilesystemPort",
    "ReadRoot",
    "WriteEntry",
    "WriteFilesystemPort",
    "WriteReport",
    "WriteRoot",
]
