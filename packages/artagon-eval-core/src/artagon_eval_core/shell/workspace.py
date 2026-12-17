"""Isolated 0700 trial workspaces under `/var/tmp/art-eval-<uid>/` with `O_NOFOLLOW` snapshots."""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import Final
from urllib.parse import quote

from expression import Error, Ok
from expression.core.option import of_optional
from pydantic import TypeAdapter, ValidationError
from rpds import HashTrieMap

from artagon_eval_core.domain.billing import AMBIENT_INSTRUCTION_MARKERS
from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import RelativeRepoPath, TrialId, parse_trial_id
from artagon_eval_core.domain.trace_models import FileChangeKind, FileDiffRecord
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_core.ports.effects import FilesystemPort
from artagon_eval_core.shell.custody_fs import is_symlink, open_regular_nofollow, tamper

__all__ = [
    "TrialLayout",
    "WorkspaceSnapshot",
    "create_trial_layout",
    "diff_snapshots",
    "eval_base_candidates",
    "quarantine_instructions",
    "remove_trial_layout",
    "resolve_eval_base_dir",
    "scan_ancestor_contamination",
    "snapshot_workspace",
    "stage_fixture",
]

_MAX_DEPTH: Final[int] = 32
_SUBDIRS: Final[tuple[str, ...]] = ("ws", "home", "cfg", "tmp", "shim-bin", "trace", "quarantine")
_AMBIENT: Final[frozenset[str]] = frozenset(m.casefold() for m in AMBIENT_INSTRUCTION_MARKERS)
_REL_PATH: Final[TypeAdapter[str]] = TypeAdapter(RelativeRepoPath)
_WRITE_FLAGS: Final[int] = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC

type _Digest = tuple[str, int]
type WorkspaceSnapshot = HashTrieMap[str, _Digest]


class TrialLayout(FrozenModel):
    """Per-trial 0700 directory tree; every path is inside `root`."""

    trial_id: TrialId
    root: Path
    workspace: Path
    home: Path
    harness_home: Path
    tmp: Path
    shim_bin: Path
    trace: Path
    quarantine: Path


def eval_base_candidates(uid: int) -> tuple[Path, ...]:
    return (Path(f"/var/tmp/art-eval-{uid}"), Path(f"/tmp/art-eval-{uid}"))  # noqa: S108


def scan_ancestor_contamination(target: Path) -> tuple[str, ...]:
    """Return `ancestor/marker` for each ambient instruction marker in a parent directory."""
    found: list[str] = []
    for ancestor in Path(os.path.realpath(target)).parents:
        try:
            names = os.listdir(ancestor)
        except OSError:
            continue
        found.extend(f"{ancestor}/{name}" for name in names if name.casefold() in _AMBIENT)
    return tuple(sorted(found))


def _admit_base(fs: FilesystemPort, candidate: Path, *, verify_ancestors: bool) -> EvalResult[Path]:
    if is_symlink(candidate):
        return Error(tamper("symlink_eval_base"))
    if verify_ancestors and scan_ancestor_contamination(candidate):
        return Error(tamper("ancestor_contamination"))
    return fs.create_private_dir_0700(candidate).map(lambda made: Path(os.path.realpath(made)))


def resolve_eval_base_dir(
    fs: FilesystemPort,
    *,
    preferred: Path | None = None,
    uid: int | None = None,
    verify_ancestors: bool = True,
) -> EvalResult[Path]:
    """Return the first usable 0700 eval base; a `preferred` path disables the fallbacks."""
    owner = os.geteuid() if uid is None else uid
    candidates = (preferred,) if preferred is not None else eval_base_candidates(owner)
    result: EvalResult[Path] = Error(tamper("eval_base_unavailable"))
    for candidate in candidates:
        result = _admit_base(fs, candidate, verify_ancestors=verify_ancestors)
        if result.is_ok():
            return result
    return result


def create_trial_layout(fs: FilesystemPort, base: Path, trial_id: str) -> EvalResult[TrialLayout]:
    """Create `<base>/<trial_id>` (must not exist) and its 0700 subdirectories."""
    try:
        safe_id = parse_trial_id(trial_id)
        root = base / safe_id
        os.mkdir(root, 0o700)
    except (ValueError, OSError):
        return Error(tamper("trial_dir_unavailable"))
    paths = tuple(root / name for name in _SUBDIRS)
    for subdir in paths:
        made = fs.create_private_dir_0700(subdir)
        if isinstance(made, Error):
            return Error(made.error)
    workspace, home, harness_home, tmp, shim_bin, trace, quarantine = paths
    return Ok(
        TrialLayout(
            trial_id=safe_id,
            root=root,
            workspace=workspace,
            home=home,
            harness_home=harness_home,
            tmp=tmp,
            shim_bin=shim_bin,
            trace=trace,
            quarantine=quarantine,
        )
    )


def remove_trial_layout(fs: FilesystemPort, layout: TrialLayout, base: Path) -> EvalResult[None]:
    return fs.remove_confined_tree(layout.root, boundary=base)


def _copy_file(src: Path, dst: Path, *, executable: bool) -> EvalResult[None]:
    def write(fd_in: int) -> EvalResult[None]:
        try:
            with os.fdopen(fd_in, "rb") as reader:
                fd_out = os.open(dst, _WRITE_FLAGS, 0o700 if executable else 0o600)
                with os.fdopen(fd_out, "wb") as writer:
                    shutil.copyfileobj(reader, writer)
        except OSError:
            return Error(tamper("fixture_copy_failed"))
        return Ok(None)

    return open_regular_nofollow(src).bind(write)


def _copy_entry(src: Path, dst: Path, boundary: Path, depth: int) -> EvalResult[None]:
    try:
        real = Path(os.path.realpath(src, strict=True))
        mode = os.stat(real).st_mode
    except OSError:
        return Error(tamper("escaping_fixture_symlink"))
    if boundary not in real.parents:
        return Error(tamper("escaping_fixture_symlink"))
    if stat.S_ISDIR(mode):
        return _copy_dir(real, dst, boundary, depth + 1)
    if stat.S_ISREG(mode):
        return _copy_file(real, dst, executable=bool(mode & stat.S_IXUSR))
    return Error(tamper("unsafe_fixture_special_file"))


def _copy_dir(
    src: Path, dst: Path, boundary: Path, depth: int, skip: frozenset[str] = frozenset()
) -> EvalResult[None]:
    if depth > _MAX_DEPTH:
        return Error(tamper("fixture_too_deep"))
    try:
        os.makedirs(dst, mode=0o700, exist_ok=True)
        names = sorted(os.listdir(src))
    except OSError:
        return Error(tamper("fixture_copy_failed"))
    for name in (item for item in names if item not in skip):
        copied = _copy_entry(src / name, dst / name, boundary, depth)
        if copied.is_error():
            return copied
    return Ok(None)


def quarantine_instructions(workspace: Path, quarantine: Path) -> EvalResult[tuple[str, ...]]:
    """Move ambient instruction files and directories out of the workspace; return their paths."""
    moved: list[str] = []
    try:
        for dirpath, dirnames, filenames in os.walk(workspace, followlinks=False):
            rel_dir = Path(dirpath).relative_to(workspace)
            for name in sorted((*dirnames, *filenames)):
                if name.casefold() in _AMBIENT:
                    rel = (rel_dir / name).as_posix()
                    os.replace(Path(dirpath) / name, quarantine / rel.replace("/", "__"))
                    moved.append(rel)
            dirnames[:] = [d for d in dirnames if d.casefold() not in _AMBIENT and d != ".git"]
    except OSError:
        return Error(tamper("quarantine_failed"))
    return Ok(tuple(sorted(moved)))


def stage_fixture(fixture_src: Path | None, layout: TrialLayout) -> EvalResult[tuple[str, ...]]:
    """Copy the fixture (minus top-level `.git`) into the workspace, then quarantine markers."""
    if fixture_src is None:
        return Ok(())
    boundary = Path(os.path.realpath(fixture_src))
    if not boundary.is_dir():
        return Error(tamper("fixture_not_found"))
    copied = _copy_dir(boundary, layout.workspace, boundary, 0, frozenset({".git"}))
    return copied.bind(lambda _: quarantine_instructions(layout.workspace, layout.quarantine))


def _scan(root: Path, rel: str, ignore: frozenset[str]) -> Iterator[tuple[str, os.DirEntry[str]]]:
    with os.scandir(root / rel if rel else root) as entries:
        for entry in sorted(entries, key=lambda item: item.name):
            if not rel and entry.name in ignore:
                continue
            child = f"{rel}/{entry.name}" if rel else entry.name
            if entry.is_dir(follow_symlinks=False):
                yield from _scan(root, child, ignore)
            else:
                yield child, entry


def _digest_entry(fs: FilesystemPort, entry: os.DirEntry[str]) -> EvalResult[_Digest | None]:
    path = Path(entry.path)
    if entry.is_symlink():
        target = os.readlink(path).encode("utf-8", "surrogateescape")
        link: _Digest = (hashlib.sha256(b"symlink\0" + target).hexdigest(), len(target))
        return Ok(link)
    if not entry.is_file(follow_symlinks=False):
        return Ok(None)
    size = entry.stat(follow_symlinks=False).st_size
    return fs.sha256_regular_file(path).map(lambda sha: (sha, size))


def _safe_rel(rel: str) -> str:
    """Keep a valid relative path; percent-encode one with control characters or `\\`."""
    try:
        return _REL_PATH.validate_python(rel, strict=True)
    except ValidationError:
        return quote(rel, safe="/")


def snapshot_workspace(
    fs: FilesystemPort,
    workspace: Path,
    *,
    ignore_top: frozenset[str] = frozenset({".git"}),
    max_files: int = 100_000,
) -> EvalResult[WorkspaceSnapshot]:
    """SHA-256 and size of every regular file; a symlink is hashed by its target string."""
    if is_symlink(workspace):
        return Error(tamper("symlink_workspace"))
    digests: dict[str, _Digest] = {}
    try:
        for rel, entry in _scan(workspace, "", ignore_top):
            digest = _digest_entry(fs, entry)
            if isinstance(digest, Error):
                return Error(digest.error)
            if digest.ok is not None:
                digests[_safe_rel(rel)] = digest.ok
            if len(digests) > max_files:
                return Error(tamper("workspace_too_large"))
    except (OSError, RecursionError):
        return Error(tamper("snapshot_failed"))
    return Ok(HashTrieMap(digests))


def _diff_one(
    trial_id: TrialId, rel: str, old: _Digest | None, new: _Digest | None
) -> tuple[FileDiffRecord, ...]:
    if old == new:
        return ()
    kind: FileChangeKind = "added" if old is None else "deleted" if new is None else "modified"
    before_sha, before_size = old or (None, None)
    after_sha, after_size = new or (None, None)
    record = FileDiffRecord(
        trial_id=trial_id,
        rel_path=rel,
        change_kind=kind,
        before_sha256=of_optional(before_sha),
        after_sha256=of_optional(after_sha),
        before_size=of_optional(before_size),
        after_size=of_optional(after_size),
    )
    return (record,)


def diff_snapshots(
    trial_id: TrialId, before: WorkspaceSnapshot, after: WorkspaceSnapshot
) -> tuple[FileDiffRecord, ...]:
    """Added, deleted, and modified files between two snapshots, ordered by path."""
    paths = sorted(frozenset(before) | frozenset(after))
    return tuple(
        record
        for rel in paths
        for record in _diff_one(trial_id, rel, before.get(rel), after.get(rel))
    )
