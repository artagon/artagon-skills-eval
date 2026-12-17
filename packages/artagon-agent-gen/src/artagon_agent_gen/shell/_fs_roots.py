"""Concrete dir_fd-pinned root handles: DirFdConfinedRoot (read) and DirFdWriteRoot (write)."""

from __future__ import annotations

import os
import stat
from types import TracebackType
from typing import Literal, Self, final, override

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.ports.filesystem import ConfinedRoot, PinnedRootId
from artagon_agent_gen.shell._fs_ops import map_os_error


class DirFdConfinedRoot:
    """Read-capability dir_fd-pinned root handle holding an open directory descriptor."""

    __slots__ = ("_dir_fd", "_root_id")
    _root_id: PinnedRootId
    _dir_fd: int | None

    def __init__(self, *, root_id: PinnedRootId, dir_fd: int) -> None:
        self._root_id = root_id
        self._dir_fd = dir_fd

    @property
    def root_id(self) -> PinnedRootId:
        return self._root_id

    @property
    def writable(self) -> bool:
        return False

    @property
    def is_closed(self) -> bool:
        return self._dir_fd is None

    def require_fd(self) -> int:
        """Return the open directory descriptor or fail closed if closed."""
        if self._dir_fd is None:
            raise DomainError(
                "Confined root handle is closed",
                exit_code=ExitCode.IO_CONFIG,
                reason_code=ReasonCode.IO_CONFIG_ERROR,
            )
        return self._dir_fd

    def close(self) -> None:
        """Close the pinned directory descriptor idempotently."""
        if self._dir_fd is not None:
            fd, self._dir_fd = self._dir_fd, None
            os.close(fd)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc: BaseException | None,
        _tb: TracebackType | None,
    ) -> None:
        self.close()


@final
class DirFdWriteRoot(DirFdConfinedRoot):
    """Write-capability root (nominal subtype; satisfies the ``WriteRoot`` protocol)."""

    __slots__ = ()

    @property
    @override
    def writable(self) -> Literal[True]:
        return True


def require_pinned_root(root: ConfinedRoot, *, require_writable: bool) -> DirFdConfinedRoot:
    """Return the concrete pinned root after re-verifying its (dev, ino) identity."""
    if not isinstance(root, DirFdConfinedRoot):
        raise DomainError(
            "Incompatible ConfinedRoot implementation",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.IO_CONFIG_ERROR,
        )
    fd = root.require_fd()
    if require_writable and not isinstance(root, DirFdWriteRoot):
        raise DomainError(
            "Confined root handle is read-only",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.IO_CONFIG_ERROR,
        )
    try:
        st = os.fstat(fd)
    except OSError as exc:
        raise map_os_error(exc, "root") from exc
    if st.st_dev != root.root_id.dev or st.st_ino != root.root_id.ino:
        raise DomainError(
            "Pinned root identity changed since open",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
        )
    return root


def verify_pinned_writable(root: DirFdConfinedRoot) -> None:
    """Re-verify a writable pinned root (used just before each atomic commit)."""
    _ = require_pinned_root(root, require_writable=True)


def fstat_dir_or_raise(root_fd: int) -> os.stat_result:
    """fstat ``root_fd`` and fail closed unless it is a live directory."""
    st = os.fstat(root_fd)
    if not stat.S_ISDIR(st.st_mode) or st.st_nlink == 0:
        raise DomainError(
            "Root path is not a live directory",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
        )
    return st


__all__ = [
    "DirFdConfinedRoot",
    "DirFdWriteRoot",
    "fstat_dir_or_raise",
    "require_pinned_root",
    "verify_pinned_writable",
]
