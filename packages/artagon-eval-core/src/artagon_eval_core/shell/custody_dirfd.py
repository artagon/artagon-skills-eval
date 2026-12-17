"""Dirfd-anchored `O_DIRECTORY | O_NOFOLLOW` confinement and secret-file cleanup primitives."""

from __future__ import annotations

import os
import secrets
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from expression import Error, Ok
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalError, EvalResult, IsolationTamperError
from artagon_eval_core.domain.primitives import RedactedJsonValue, static_redacted_literal
from artagon_eval_core.ports.effects import SecretScrubberPort
from artagon_eval_core.shell.custody_fs import tamper

__all__ = [
    "OwnedDirFd",
    "atomic_write_confined_0600",
    "cleanup_secret_files",
    "open_dir_confined",
    "open_root_fd",
    "unlink_confined_nofollow",
    "verify_root_fd",
]


@dataclass(slots=True)
class OwnedDirFd:
    """Single-owner wrapper around an admitted directory fd with idempotent close."""

    fd: int | None

    def close(self) -> None:
        if self.fd is not None:
            raw, self.fd = self.fd, None
            try:
                os.close(raw)
            except OSError:
                return


_DIR_FLAGS: Final[int] = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_CREATE_0600: Final[int] = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC


def _valid_part(part: str) -> bool:
    return bool(part) and part not in (".", "..") and "/" not in part


def _open_step(parent_fd: int | None, path: Path | str, flags: int) -> EvalResult[int | None]:
    try:
        fd = os.open(path, flags) if parent_fd is None else os.open(path, flags, dir_fd=parent_fd)
    except FileNotFoundError:
        return Ok(None)
    except OSError:
        return Error(tamper("dir_open_rejected"))
    return Ok(fd)


def _verify_subdir_fd(root: Path, root_fd: int, sub: str) -> bool:
    opened = open_dir_confined(root, (sub,), root_fd=root_fd)
    if isinstance(opened, Error) or opened.ok is None:
        return False
    try:
        st_path, st_fd = os.lstat(root / sub), os.fstat(opened.ok)
        return stat.S_ISDIR(st_path.st_mode) and os.path.samestat(st_path, st_fd)
    except OSError:
        return False
    finally:
        os.close(opened.ok)


def verify_root_fd(
    root: Path, root_fd: int | None, subdirs: tuple[str, ...] = ("ws", "trace")
) -> EvalResult[None]:
    """Fail closed if `root` or required `subdirs` no longer match the admitted non-symlink dirs."""
    if root_fd is None:
        return Ok(None)
    try:
        st_path, st_fd = os.lstat(root), os.fstat(root_fd)
    except OSError:
        return Error(tamper("trial_root_replaced"))
    if not (stat.S_ISDIR(st_path.st_mode) and os.path.samestat(st_path, st_fd)):
        return Error(tamper("trial_root_replaced"))
    if not all(_verify_subdir_fd(root, root_fd, sub) for sub in subdirs):
        return Error(tamper("trial_root_replaced"))
    return Ok(None)


def _discard_at(dir_fd: int, name: str) -> bool:
    try:
        os.unlink(name, dir_fd=dir_fd)
    except OSError:
        return False
    return True


def atomic_write_confined_0600(
    root: Path, rel_parts: tuple[str, ...], data: bytes, *, root_fd: int | None = None
) -> EvalResult[None]:
    """Atomically write a 0600 regular file strictly under pinned `root_fd` using `dir_fd`."""
    if not rel_parts or not _valid_part(rel_parts[-1]):
        return Error(tamper("atomic_write_failed"))
    parent = open_dir_confined(root, rel_parts[:-1], root_fd=root_fd)
    if isinstance(parent, Error) or parent.ok is None:
        return Error(tamper("trial_root_replaced"))
    final_name = rel_parts[-1]
    tmp_name = f".{final_name}.{secrets.token_hex(8)}.tmp"
    try:
        fd = os.open(tmp_name, _CREATE_0600, 0o600, dir_fd=parent.ok)
        with os.fdopen(fd, "wb") as handle:
            os.fchmod(handle.fileno(), 0o600)
            _ = handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, final_name, src_dir_fd=parent.ok, dst_dir_fd=parent.ok)
        os.fsync(parent.ok)
    except OSError:
        _ = _discard_at(parent.ok, tmp_name)
        return Error(tamper("atomic_write_failed"))
    finally:
        os.close(parent.ok)
    return Ok(None)


def open_root_fd(base: Path, name: str) -> EvalResult[int]:
    """Open `<base>/<name>` from trusted parent `base` via `O_DIRECTORY | O_NOFOLLOW`."""
    if not _valid_part(name):
        return Error(tamper("dir_open_rejected"))
    base_res = _open_step(None, base, _DIR_FLAGS)
    if isinstance(base_res, Error) or base_res.ok is None:
        return Error(tamper("dir_open_rejected"))
    child = _open_step(base_res.ok, name, _DIR_FLAGS)
    os.close(base_res.ok)
    if isinstance(child, Error) or child.ok is None:
        return Error(tamper("dir_open_rejected"))
    return Ok(child.ok)


def _dup_or_open_root(root: Path, root_fd: int | None) -> EvalResult[int | None]:
    if root_fd is not None:
        try:
            return Ok(os.dup(root_fd))
        except OSError:
            return Error(tamper("dir_open_rejected"))
    return _open_step(None, root, _DIR_FLAGS)


def open_dir_confined(
    root: Path, rel_parts: tuple[str, ...], *, root_fd: int | None = None
) -> EvalResult[int | None]:
    """Open `root / rel_parts` via `O_DIRECTORY | O_NOFOLLOW` steps; prefers pinned `root_fd`."""
    cur = _dup_or_open_root(root, root_fd)
    if isinstance(cur, Error) or cur.ok is None:
        return cur
    cur_fd = cur.ok
    for part in rel_parts:
        if not _valid_part(part):
            os.close(cur_fd)
            return Error(tamper("dir_open_rejected"))
        nxt = _open_step(cur_fd, part, _DIR_FLAGS)
        os.close(cur_fd)
        if isinstance(nxt, Error) or nxt.ok is None:
            return nxt
        cur_fd = nxt.ok
    return Ok(cur_fd)


def _relative_under_root(root: Path, target: Path) -> tuple[str, ...] | None:
    real_root = Path(os.path.realpath(root))
    for base in (root, real_root):
        try:
            parts = target.relative_to(base).parts
        except ValueError:
            continue
        return parts if parts and ".." not in parts else None
    return None


def unlink_confined_nofollow(
    root: Path, target: Path, *, root_fd: int | None = None
) -> EvalResult[None]:
    """Unlink `target` strictly beneath `root` via dirfd-anchored `O_NOFOLLOW` steps."""
    parts = _relative_under_root(root, target)
    if parts is None:
        return Error(tamper("secret_cleanup_failed"))
    parent = open_dir_confined(root, parts[:-1], root_fd=root_fd)
    if isinstance(parent, Error):
        return Error(tamper("secret_cleanup_failed"))
    if parent.ok is None:
        return Ok(None)
    try:
        os.unlink(parts[-1], dir_fd=parent.ok)
    except FileNotFoundError:
        return Ok(None)
    except OSError:
        return Error(tamper("secret_cleanup_failed"))
    finally:
        os.close(parent.ok)
    return Ok(None)


def cleanup_secret_files(
    trial_root: Path,
    paths: tuple[Path, ...],
    *,
    root_fd: int | None = None,
    prior_error: EvalError | None = None,
    scrubber: SecretScrubberPort | None = None,
) -> EvalResult[None]:
    """Unlink staged one-shot secret files via dirfd `O_NOFOLLOW`; return typed error on failure."""
    failed = [
        isinstance(unlink_confined_nofollow(trial_root, p, root_fd=root_fd), Error) for p in paths
    ]
    if not any(failed):
        return Ok(None)
    details: dict[str, RedactedJsonValue] = {}
    if prior_error is not None:
        details["original_exit_code"] = int(prior_error.exit_code)
        if scrubber is not None:
            details["original_reason_code"] = scrubber.scrub(prior_error.reason_code)
    msg = static_redacted_literal("Staged one-shot secret file could not be unlinked")
    return Error(
        IsolationTamperError(
            reason_code="secret_cleanup_failed", message=msg, details=HashTrieMap(details)
        )
    )
