"""Dirfd-anchored `O_NOFOLLOW` workspace snapshotter bound to an admitted trial-root fd."""

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path
from typing import Final
from urllib.parse import quote

from expression import Error, Ok
from pydantic import TypeAdapter, ValidationError
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import RelativeRepoPath, Sha256Hex
from artagon_eval_core.ports import effects as fx
from artagon_eval_core.shell.custody_dirfd import atomic_write_confined_0600, open_dir_confined
from artagon_eval_core.shell.custody_fs import tamper
from artagon_eval_core.shell.workspace import TrialLayout, WorkspaceSnapshot, snapshot_workspace

__all__ = ["snapshot_trial_workspace", "snapshot_workspace_confined", "write_subject_logs"]

type _Digest = tuple[Sha256Hex, int]

_DIR_FLAGS: Final[int] = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_FILE_FLAGS: Final[int] = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_CHUNK_BYTES: Final[int] = 65_536
_REL_PATH: Final[TypeAdapter[str]] = TypeAdapter(RelativeRepoPath)


def _safe_rel(rel: str) -> str:
    try:
        return _REL_PATH.validate_python(rel, strict=True)
    except ValidationError:
        return quote(rel, safe="/")


def _hash_regular_at(dir_fd: int, name: str) -> EvalResult[_Digest]:
    try:
        fd = os.open(name, _FILE_FLAGS, dir_fd=dir_fd)
    except OSError:
        return Error(tamper("open_rejected"))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            os.close(fd)
            return Error(tamper("not_regular_file"))
        handle = os.fdopen(fd, "rb")
    except OSError:
        os.close(fd)
        return Error(tamper("hash_failed"))
    try:
        digest = hashlib.sha256()
        with handle:
            while chunk := handle.read(_CHUNK_BYTES):
                digest.update(chunk)
    except OSError:
        return Error(tamper("hash_failed"))
    return Ok((digest.hexdigest(), st.st_size))


def _digest_entry_at(dir_fd: int, entry: os.DirEntry[str]) -> EvalResult[_Digest | None]:
    if entry.is_symlink():
        try:
            target = os.readlink(entry.name, dir_fd=dir_fd).encode("utf-8", "surrogateescape")
        except OSError:
            return Error(tamper("snapshot_failed"))
        return Ok((hashlib.sha256(b"symlink\0" + target).hexdigest(), len(target)))
    if not entry.is_file(follow_symlinks=False):
        return Ok(None)
    return _hash_regular_at(dir_fd, entry.name)


def _visit_entry(
    dir_fd: int,
    entry: os.DirEntry[str],
    child_rel: str,
    ignore_top: frozenset[str],
    max_files: int,
    digests: dict[str, _Digest],
) -> EvalResult[None]:
    if entry.is_dir(follow_symlinks=False):
        return _descend_dir(dir_fd, entry.name, child_rel, ignore_top, max_files, digests)
    dig = _digest_entry_at(dir_fd, entry)
    if isinstance(dig, Error):
        return Error(dig.error)
    if dig.ok is not None:
        digests[_safe_rel(child_rel)] = dig.ok
    if len(digests) > max_files:
        return Error(tamper("workspace_too_large"))
    return Ok(None)


def _walk_snapshot_fd(
    dir_fd: int,
    rel: str,
    ignore_top: frozenset[str],
    max_files: int,
    digests: dict[str, _Digest],
) -> EvalResult[None]:
    try:
        with os.scandir(dir_fd) as it:
            entries = sorted(it, key=lambda item: item.name)
    except OSError:
        return Error(tamper("snapshot_failed"))
    for entry in entries:
        if not rel and entry.name in ignore_top:
            continue
        child_rel = f"{rel}/{entry.name}" if rel else entry.name
        res = _visit_entry(dir_fd, entry, child_rel, ignore_top, max_files, digests)
        if isinstance(res, Error):
            return res
    return Ok(None)


def _descend_dir(
    parent_fd: int,
    name: str,
    child_rel: str,
    ignore_top: frozenset[str],
    max_files: int,
    digests: dict[str, _Digest],
) -> EvalResult[None]:
    try:
        child_fd = os.open(name, _DIR_FLAGS, dir_fd=parent_fd)
    except OSError:
        return Error(tamper("snapshot_failed"))
    try:
        return _walk_snapshot_fd(child_fd, child_rel, ignore_top, max_files, digests)
    finally:
        os.close(child_fd)


def snapshot_workspace_confined(
    trial_root: Path,
    *,
    root_fd: int | None,
    subdir: str = "ws",
    ignore_top: frozenset[str] = frozenset({".git"}),
    max_files: int = 100_000,
) -> EvalResult[WorkspaceSnapshot]:
    """Snapshot `<trial_root>/<subdir>` strictly via `O_DIRECTORY | O_NOFOLLOW` dirfds."""
    opened = open_dir_confined(trial_root, (subdir,), root_fd=root_fd)
    if isinstance(opened, Error) or opened.ok is None:
        return Error(tamper("trial_root_replaced"))
    digests: dict[str, _Digest] = {}
    try:
        walked = _walk_snapshot_fd(opened.ok, "", ignore_top, max_files, digests)
    except (OSError, RecursionError):
        return Error(tamper("snapshot_failed"))
    finally:
        os.close(opened.ok)
    if isinstance(walked, Error):
        return Error(walked.error)
    return Ok(HashTrieMap(digests))


def snapshot_trial_workspace(
    fs: fx.FilesystemPort, layout: TrialLayout, root_fd: int | None
) -> EvalResult[WorkspaceSnapshot]:
    """Snapshot `layout.workspace` via pinned `root_fd` when present, else `fs`."""
    if root_fd is not None:
        return snapshot_workspace_confined(
            layout.root, root_fd=root_fd, subdir=layout.workspace.name
        )
    return snapshot_workspace(fs, layout.workspace)


def write_subject_logs(
    fs: fx.FilesystemPort,
    scrubber: fx.SecretScrubberPort,
    layout: TrialLayout,
    root_fd: int | None,
    result: fx.SubprocessResult,
) -> EvalResult[None]:
    """Write scrubbed stdout/stderr 0600 logs via pinned `root_fd` (or `fs` fallback)."""
    out = scrubber.scrub(result.stdout).encode("utf-8")
    err = scrubber.scrub(result.stderr).encode("utf-8")
    if root_fd is not None:
        tdir = layout.trace.name
        return atomic_write_confined_0600(
            layout.root, (tdir, "subject.stdout.log"), out, root_fd=root_fd
        ).bind(
            lambda _: atomic_write_confined_0600(
                layout.root, (tdir, "subject.stderr.log"), err, root_fd=root_fd
            )
        )
    return fs.atomic_write_0600(layout.trace / "subject.stdout.log", out).bind(
        lambda _: fs.atomic_write_0600(layout.trace / "subject.stderr.log", err)
    )
