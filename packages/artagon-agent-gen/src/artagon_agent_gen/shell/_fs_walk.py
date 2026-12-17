"""Iterative, depth-bounded, never-follow dir_fd tree walk with a typed ``WalkReport``.

The walk uses an explicit stack (no recursion), refuses mount crossings, and never
follows symlinks. Non-regular entries are either collected into ``WalkReport.skipped``
(``mode="report"``) or rejected fail-closed with exit 4 (``mode="reject"``).
"""

from __future__ import annotations

import contextlib
import os
import stat
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final, Literal

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.primitives import SafeRelPath
from artagon_agent_gen.shell._fs_ops import (
    DIR_OPEN_FLAGS,
    map_os_error,
    validate_rel_path_or_raise,
    verify_dir_fd,
)

type WalkMode = Literal["report", "reject"]
type SkipKind = Literal[
    "symlink", "fifo", "socket", "char_device", "block_device", "hardlink", "other"
]

#: Maximum directory nesting below the walk start (the start directory is depth 0).
MAX_WALK_DEPTH: Final[int] = 64

_SPECIAL_KINDS: Final[tuple[tuple[Callable[[int], bool], SkipKind], ...]] = (
    (stat.S_ISFIFO, "fifo"),
    (stat.S_ISSOCK, "socket"),
    (stat.S_ISCHR, "char_device"),
    (stat.S_ISBLK, "block_device"),
)


@dataclass(frozen=True, slots=True)
class SkippedEntry:
    """A non-regular (or multi-link) entry observed but not listed by the walk."""

    rel_path: SafeRelPath
    kind: SkipKind


@dataclass(frozen=True, slots=True)
class WalkReport:
    """Sorted regular files plus every skipped special entry (``report`` mode)."""

    files: tuple[SafeRelPath, ...] = ()
    skipped: tuple[SkippedEntry, ...] = ()


@dataclass(frozen=True, slots=True)
class _Frame:
    fd: int
    prefix: str
    depth: int


def _skip_kind(st: os.stat_result) -> SkipKind | None:
    """Return the skip kind for a non-directory entry, or None for a listable file."""
    mode = st.st_mode
    if stat.S_ISLNK(mode):
        return "symlink"
    if stat.S_ISREG(mode):
        return None if st.st_nlink == 1 else "hardlink"
    for predicate, kind in _SPECIAL_KINDS:
        if predicate(mode):
            return kind
    return "other"


def _reject(kind: SkipKind) -> DomainError:
    if kind == "symlink":
        return DomainError(
            "Symlink encountered during confined directory traversal",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.SYMLINK_REJECTED,
        )
    if kind == "hardlink":
        return DomainError(
            "Hardlinked file (st_nlink != 1) encountered during confined traversal",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.HARDLINK_REJECTED,
        )
    return DomainError(
        "Special file encountered during confined traversal",
        exit_code=ExitCode.PATH_SAFETY,
        reason_code=ReasonCode.SPECIAL_FILE_REJECTED,
        details={"kind": kind},
    )


def _too_deep() -> DomainError:
    return DomainError(
        "Directory nesting exceeds the maximum confined walk depth",
        exit_code=ExitCode.PATH_SAFETY,
        reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
        details={"max_depth": MAX_WALK_DEPTH},
    )


def _lstat_checked(dir_fd: int, name: str, root_dev: int) -> os.stat_result:
    try:
        st = os.lstat(name, dir_fd=dir_fd)
    except OSError as exc:
        raise map_os_error(exc, name) from exc
    if not stat.S_ISLNK(st.st_mode) and st.st_dev != root_dev:
        raise DomainError(
            "Mount boundary crossing during confined traversal",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
        )
    return st


def _open_subdir(dir_fd: int, name: str, root_dev: int) -> int:
    try:
        sub_fd = os.open(name, DIR_OPEN_FLAGS, dir_fd=dir_fd)
    except OSError as exc:
        raise map_os_error(exc, name) from exc
    verify_dir_fd(sub_fd, root_dev)
    return sub_fd


@dataclass(slots=True)
class _Walker:
    root_dev: int
    mode: WalkMode
    stack: list[_Frame]
    files: list[SafeRelPath]
    skipped: list[SkippedEntry]

    def visit(self, frame: _Frame, name: str) -> None:
        st = _lstat_checked(frame.fd, name, self.root_dev)
        rel = f"{frame.prefix}/{name}" if frame.prefix else name
        if stat.S_ISDIR(st.st_mode):
            if frame.depth + 1 > MAX_WALK_DEPTH:
                raise _too_deep()
            sub_fd = _open_subdir(frame.fd, name, self.root_dev)
            self.stack.append(_Frame(fd=sub_fd, prefix=rel, depth=frame.depth + 1))
            return
        kind = _skip_kind(st)
        if kind is None:
            self.files.append(validate_rel_path_or_raise(rel))
        elif self.mode == "reject":
            raise _reject(kind)
        else:
            self.skipped.append(SkippedEntry(validate_rel_path_or_raise(rel), kind))

    def drain_one(self) -> None:
        frame = self.stack.pop()
        try:
            try:
                names = sorted(os.listdir(frame.fd))
            except OSError as exc:
                raise map_os_error(exc, frame.prefix or ".") from exc
            for name in names:
                self.visit(frame, name)
        finally:
            os.close(frame.fd)

    def close_all(self) -> None:
        while self.stack:
            with contextlib.suppress(OSError):
                os.close(self.stack.pop().fd)


def walk_regular_files(
    dir_fd: int,
    root_dev: int,
    prefix: str,
    *,
    mode: WalkMode = "report",
) -> WalkReport:
    """Iteratively walk ``dir_fd`` (borrowed, not closed) up to ``MAX_WALK_DEPTH`` levels."""
    walker = _Walker(root_dev=root_dev, mode=mode, stack=[], files=[], skipped=[])
    walker.stack.append(_Frame(fd=os.dup(dir_fd), prefix=prefix, depth=0))
    try:
        while walker.stack:
            walker.drain_one()
    finally:
        walker.close_all()
    return WalkReport(
        files=tuple(sorted(walker.files)),
        skipped=tuple(sorted(walker.skipped, key=lambda entry: str(entry.rel_path))),
    )


def legacy_listing(report: WalkReport) -> tuple[SafeRelPath, ...]:
    """v2.1.0 ``list_regular_files`` contract: symlinks fail closed, other skips are silent."""
    if any(entry.kind == "symlink" for entry in report.skipped):
        raise _reject("symlink")
    return report.files


__all__ = [
    "MAX_WALK_DEPTH",
    "SkipKind",
    "SkippedEntry",
    "WalkMode",
    "WalkReport",
    "legacy_listing",
    "walk_regular_files",
]
