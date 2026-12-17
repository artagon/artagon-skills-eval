"""Concrete POSIX `FilesystemPort`: `O_NOFOLLOW` reads, 0700/0600 modes, atomic replace, flock."""

from __future__ import annotations

import fcntl
import hashlib
import os
import secrets
import shutil
import stat
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Final

from expression import Error, Ok
from pydantic import TypeAdapter, ValidationError

from artagon_eval_core.domain.errors import EvalError, EvalResult, IsolationTamperError
from artagon_eval_core.domain.primitives import (
    ConfinedScratchPath,
    RelativeRepoPath,
    Sha256Hex,
    parse_campaign_id,
    static_redacted_literal,
)
from artagon_eval_core.ports.effects import FilesystemPort

__all__ = [
    "PosixFilesystemPort",
    "atomic_write_mode",
    "is_symlink",
    "open_regular_nofollow",
    "tamper",
]

_READ_FLAGS: Final[int] = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_CREATE_FLAGS: Final[int] = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
_LOCK_FLAGS: Final[int] = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC
_CHUNK_BYTES: Final[int] = 65_536
_REL_PATH: Final[TypeAdapter[str]] = TypeAdapter(RelativeRepoPath)


def tamper(reason_code: str) -> EvalError:
    """Build the fail-closed `IsolationTamperError` (exit 5) for one confinement violation."""
    return IsolationTamperError(
        reason_code=reason_code,
        message=static_redacted_literal("Filesystem confinement check rejected the operation"),
    )


def is_symlink(path: Path) -> bool:
    """True for a symlink, and for any path whose type cannot be read (fail closed)."""
    try:
        return stat.S_ISLNK(os.lstat(path).st_mode)
    except FileNotFoundError:
        return False
    except OSError:
        return True


def open_regular_nofollow(path: Path) -> EvalResult[int]:
    """Open `path` read-only without following a final symlink; reject non-regular files."""
    try:
        fd = os.open(path, _READ_FLAGS)
    except OSError:
        return Error(tamper("open_rejected"))
    try:
        regular = stat.S_ISREG(os.fstat(fd).st_mode)
    except OSError:
        regular = False
    if not regular:
        os.close(fd)
        return Error(tamper("not_regular_file"))
    return Ok(fd)


def _read_fd(fd: int, max_bytes: int) -> EvalResult[bytes]:
    try:
        with os.fdopen(fd, "rb") as handle:
            data = handle.read(max_bytes + 1)
    except OSError:
        return Error(tamper("read_failed"))
    return Ok(data) if len(data) <= max_bytes else Error(tamper("file_too_large"))


def _hash_fd(fd: int) -> EvalResult[Sha256Hex]:
    digest = hashlib.sha256()
    try:
        with os.fdopen(fd, "rb") as handle:
            while chunk := handle.read(_CHUNK_BYTES):
                digest.update(chunk)
    except OSError:
        return Error(tamper("hash_failed"))
    return Ok(digest.hexdigest())


def _has_symlink_component(root: Path, parts: tuple[str, ...]) -> bool:
    current = root
    for part in parts:
        current = current / part
        if is_symlink(current):
            return True
    return False


def _discard(path: Path) -> bool:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        return False
    return True


def _fsync_dir(path: Path) -> bool:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    except OSError:
        return False
    try:
        os.fsync(fd)
    except OSError:
        return False
    finally:
        os.close(fd)
    return True


def _require_dir(path: Path) -> EvalResult[Path]:
    try:
        is_dir = stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        is_dir = False
    return Ok(path) if is_dir else Error(tamper("scratch_dir_missing"))


def atomic_write_mode(path: Path, data: bytes, *, mode: int) -> EvalResult[None]:
    """Atomically write `data` to non-symlink `path` with exact owner-only `mode`."""
    if mode & 0o077:
        return Error(tamper("unsafe_file_mode"))
    if is_symlink(path) or is_symlink(path.parent):
        return Error(tamper("symlink_write_target"))
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    try:
        fd = os.open(tmp, _CREATE_FLAGS, mode)
        with os.fdopen(fd, "wb") as handle:
            os.fchmod(handle.fileno(), mode)
            _ = handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except OSError:
        _ = _discard(tmp)
        return Error(tamper("atomic_write_failed"))
    _ = _fsync_dir(path.parent)
    return Ok(None)


def _decode_utf8(data: bytes) -> EvalResult[str]:
    try:
        return Ok(data.decode("utf-8"))
    except UnicodeDecodeError:
        return Error(tamper("invalid_utf8"))


class PosixFilesystemPort(FilesystemPort):
    """Symlink-hostile filesystem effects; every failure is `Error(IsolationTamperError)`."""

    def resolve_contained(self, root: Path, rel_path: RelativeRepoPath) -> EvalResult[Path]:
        try:
            rel = _REL_PATH.validate_python(rel_path, strict=True)
            real_root = Path(os.path.realpath(root, strict=True))
        except (ValidationError, OSError):
            return Error(tamper("invalid_contained_path"))
        if _has_symlink_component(real_root, Path(rel).parts):
            return Error(tamper("symlink_component"))
        return Ok(real_root / rel)

    def confine_scratch_dir(
        self, repo_root: Path, run_dir_arg: str | Path, *, create: bool = True
    ) -> EvalResult[ConfinedScratchPath]:
        try:
            repo_real = Path(os.path.realpath(repo_root, strict=True))
            raw = Path(run_dir_arg)
            norm = Path(os.path.normpath(raw if raw.is_absolute() else repo_real / raw))
            candidate = Path(os.path.realpath(norm.parent)) / norm.name
            run_id = parse_campaign_id(candidate.name)
            confined = ConfinedScratchPath.from_validated(repo_real, candidate, run_id)
        except (OSError, ValueError):
            return Error(tamper("run_dir_outside_scratch"))
        if is_symlink(candidate):
            return Error(tamper("symlink_component"))
        made = self.create_private_dir_0700(candidate) if create else _require_dir(candidate)
        return made.map(lambda _: confined)

    def read_regular_bytes(self, path: Path, *, max_bytes: int = 16_777_216) -> EvalResult[bytes]:
        return open_regular_nofollow(path).bind(lambda fd: _read_fd(fd, max_bytes))

    def read_regular_utf8(self, path: Path, *, max_bytes: int = 1_048_576) -> EvalResult[str]:
        return self.read_regular_bytes(path, max_bytes=max_bytes).bind(_decode_utf8)

    def atomic_write_0600(self, path: Path, data: bytes) -> EvalResult[None]:
        return atomic_write_mode(path, data, mode=0o600)

    def create_private_dir_0700(self, path: Path) -> EvalResult[Path]:
        try:
            os.makedirs(path, mode=0o700, exist_ok=True)
            info = os.lstat(path)
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
                return Error(tamper("unsafe_private_dir"))
            if stat.S_IMODE(info.st_mode) != 0o700:
                os.chmod(path, 0o700)
        except OSError:
            return Error(tamper("private_dir_failed"))
        return Ok(path)

    def remove_confined_tree(self, target: Path, *, boundary: Path) -> EvalResult[None]:
        try:
            real_boundary = Path(os.path.realpath(boundary, strict=True))
            real_target = Path(os.path.realpath(target.parent, strict=True)) / target.name
        except OSError:
            return Error(tamper("unsafe_remove"))
        inside = real_boundary in real_target.parents and target.name not in ("", ".", "..")
        if not inside or is_symlink(real_target):
            return Error(tamper("unsafe_remove"))
        try:
            shutil.rmtree(real_target)
        except FileNotFoundError:
            return Ok(None)
        except OSError:
            return Error(tamper("remove_failed"))
        return Ok(None)

    def sha256_regular_file(self, path: Path) -> EvalResult[Sha256Hex]:
        return open_regular_nofollow(path).bind(_hash_fd)

    @contextmanager
    def exclusive_lock(self, lock_path: Path) -> Generator[EvalResult[None]]:
        try:
            fd = os.open(lock_path, _LOCK_FLAGS, 0o600)
        except OSError:
            yield Error(tamper("lock_open_failed"))
            return
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
        except OSError:
            os.close(fd)
            yield Error(tamper("lock_failed"))
            return
        try:
            yield Ok(None)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
