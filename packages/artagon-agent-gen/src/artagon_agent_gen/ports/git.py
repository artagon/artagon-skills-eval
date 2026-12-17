"""Pure Git worktree and tracked-file inspection Protocol port."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from artagon_agent_gen.domain.primitives import SafeRelPath


class GitPort(Protocol):
    """Read-only Git repository inspection port."""

    def is_git_worktree(self, root: Path) -> bool: ...

    def list_tracked_files(self, root: Path) -> tuple[SafeRelPath, ...]: ...


__all__ = ["GitPort"]
