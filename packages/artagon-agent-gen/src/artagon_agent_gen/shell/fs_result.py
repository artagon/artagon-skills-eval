"""Railway (``AgentResult``) adapter over DirFdFilesystemAdapter for ``v3`` modules.

Implements ``ReadFilesystemPort`` and ``WriteFilesystemPort``: ``DomainError``
raised by the legacy raising adapter is captured into ``Error`` and writes
statically require a ``WriteRoot`` capability.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.primitives import SafeRelPath
from artagon_agent_gen.domain.result import AgentResult, Error, Ok, capture
from artagon_agent_gen.ports.filesystem import (
    ExistingFileSnapshot,
    ReadRoot,
    WriteEntry,
    WriteRoot,
)
from artagon_agent_gen.shell._fs_roots import DirFdWriteRoot
from artagon_agent_gen.shell._fs_walk import WalkMode, WalkReport
from artagon_agent_gen.shell.fs import DirFdFilesystemAdapter


def _as_read_root(root: ReadRoot) -> ReadRoot:
    return root


def _require_write_root(root: ReadRoot) -> AgentResult[WriteRoot]:
    if isinstance(root, DirFdWriteRoot):
        return Ok(root)
    return Error(
        DomainError(
            "Confined root handle is not a write capability",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.IO_CONFIG_ERROR,
        )
    )


@dataclass(frozen=True, slots=True)
class ResultFilesystemAdapter:
    """``AgentResult``-returning confined filesystem adapter (Read + Write ports)."""

    inner: DirFdFilesystemAdapter = field(default_factory=DirFdFilesystemAdapter)

    def open_read_root(self, path: Path) -> AgentResult[ReadRoot]:
        """Open a read-only pinned root."""
        return capture(lambda: _as_read_root(self.inner.open_root(path, writable=False)))

    def open_write_root(self, path: Path) -> AgentResult[WriteRoot]:
        """Open a writable pinned root carrying the ``WriteRoot`` capability."""
        opened = capture(lambda: _as_read_root(self.inner.open_root(path, writable=True)))
        match opened:
            case Ok(ok=root):
                return _require_write_root(root)
            case Error(error=err):
                return Error(err)

    def read_snapshot(
        self,
        root: ReadRoot,
        rel_path: SafeRelPath,
    ) -> AgentResult[ExistingFileSnapshot]:
        """Read a confined regular-file snapshot."""
        return capture(lambda: self.inner.read_regular_snapshot(root, rel_path))

    def list_files(
        self,
        root: ReadRoot,
        rel_dir: SafeRelPath | None = None,
    ) -> AgentResult[tuple[SafeRelPath, ...]]:
        """List confined regular files in sorted order."""
        return capture(lambda: self.inner.list_regular_files(root, rel_dir))

    def walk_report(
        self,
        root: ReadRoot,
        rel_dir: SafeRelPath | None = None,
        mode: WalkMode = "report",
    ) -> AgentResult[WalkReport]:
        """Walk confined regular files, reporting or rejecting special entries."""
        return capture(lambda: self.inner.walk_report(root, rel_dir, mode))

    def write_cas(
        self,
        root: WriteRoot,
        entry: WriteEntry,
    ) -> AgentResult[ExistingFileSnapshot]:
        """Atomically CAS-write one confined file through a ``WriteRoot``."""
        return capture(lambda: self.inner.write_atomic_cas(root, entry))

    def write_batch_cas(
        self,
        root: WriteRoot,
        entries: Sequence[WriteEntry],
    ) -> AgentResult[tuple[ExistingFileSnapshot, ...]]:
        """Lock, pre-verify every CAS precondition, then write all entries."""
        return capture(lambda: self.inner.write_batch_atomic_cas(root, entries))

    def close_root(self, root: ReadRoot) -> None:
        """Close an open root handle idempotently."""
        self.inner.close_root(root)


__all__ = ["ResultFilesystemAdapter"]
