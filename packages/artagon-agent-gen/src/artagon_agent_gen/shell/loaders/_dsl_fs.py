"""Confined dir_fd source reader and redacted stderr audit emitter for Python DSL files."""

from __future__ import annotations

import fcntl
import os
import platform
import stat
import sys
from pathlib import Path
from typing import Final, Protocol, cast

import structlog

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.primitives import SafeRelPath
from artagon_agent_gen.domain.vault import SecretVault, make_redaction_processor
from artagon_agent_gen.shell._fs_io import DEFAULT_MAX_READ_BYTES
from artagon_agent_gen.shell._fs_ops import (
    O_NONBLOCK_FLAG,
    READ_OPEN_FLAGS,
    descend_dir,
    map_os_error,
    validate_rel_path_or_raise,
)
from artagon_agent_gen.shell.fs import DirFdFilesystemAdapter

_READ_CHUNK_BYTES: Final[int] = 65536
_DARWIN_SYSTEM_PREFIXES: Final[frozenset[str]] = frozenset({"var", "tmp", "etc"})


def path_err(message: str, reason: ReasonCode = ReasonCode.PATH_SAFETY_VIOLATION) -> DomainError:
    """Build a standard PATH_SAFETY DomainError."""
    return DomainError(message, exit_code=ExitCode.PATH_SAFETY, reason_code=reason)


def io_err(message: str) -> DomainError:
    """Build a standard IO_CONFIG DomainError."""
    return DomainError(
        message, exit_code=ExitCode.IO_CONFIG, reason_code=ReasonCode.IO_CONFIG_ERROR
    )


def parse_python_spec_ref(spec_ref: str | Path) -> tuple[Path, str | None]:
    """Split ``path/to/spec.py[:entrypoint]`` into ``(Path, entrypoint_or_None)``."""
    raw = str(spec_ref)
    if "\x00" in raw:
        raise path_err("NUL byte in Python DSL path is forbidden")
    if ":" in raw:
        path_part, attr = raw.rsplit(":", 1)
        if path_part.lower().endswith(".py") and attr:
            return Path(path_part), attr
    return Path(raw), None


def _normalize_darwin_system_prefix(path: Path) -> Path:
    if platform.system() != "Darwin" or not path.is_absolute():
        return path
    parts = path.parts
    if len(parts) >= 2 and parts[1] in _DARWIN_SYSTEM_PREFIXES:
        prefix = Path("/") / parts[1]
        if os.path.realpath(prefix) == f"/private/{parts[1]}":
            return Path("/private").joinpath(*parts[1:])
    return path


def _resolve_confined_rel_path(dsl_path: Path, canon_root: Path) -> SafeRelPath:
    if ".." in dsl_path.parts:
        raise path_err("Parent traversal in Python DSL path is forbidden")
    if dsl_path.is_absolute():
        abs_dsl = _normalize_darwin_system_prefix(Path(os.path.abspath(dsl_path)))
        try:
            rel_str = abs_dsl.relative_to(canon_root).as_posix()
        except ValueError as exc:
            raise path_err("Python DSL path escapes confined project_root") from exc
    else:
        rel_str = "/".join(part for part in dsl_path.parts if part != ".")
    return validate_rel_path_or_raise(rel_str)


def _verify_parent_dir_mode(parent_fd: int) -> None:
    try:
        st = os.fstat(parent_fd)
    except OSError as exc:
        raise map_os_error(exc, "dsl_parent") from exc
    if not stat.S_ISDIR(st.st_mode):
        raise path_err("Python DSL parent is not a directory")
    if st.st_uid not in {0, os.geteuid()}:
        raise path_err("Python DSL parent directory has untrusted owner")
    if (st.st_mode & 0o022) != 0:
        raise path_err("Python DSL parent directory must not be group or world writable")


def _verify_dsl_file_stat(st: os.stat_result, root_dev: int) -> None:
    if st.st_dev != root_dev:
        raise path_err("Python DSL file crossed mount boundary")
    if not stat.S_ISREG(st.st_mode):
        raise path_err("Python DSL target must be a regular file", ReasonCode.SPECIAL_FILE_REJECTED)
    if st.st_nlink != 1:
        raise path_err("Hardlinked Python DSL file is forbidden", ReasonCode.HARDLINK_REJECTED)
    if st.st_uid != os.geteuid():
        raise path_err("Python DSL file must be owned by the current effective user")
    if (st.st_mode & 0o022) != 0:
        raise path_err("Python DSL file must not be group or world writable")
    if st.st_size > DEFAULT_MAX_READ_BYTES:
        raise io_err("Python DSL file exceeded maximum readable byte limit")


def _read_fd_once(file_fd: int) -> bytes:
    if O_NONBLOCK_FLAG != 0:
        flags = fcntl.fcntl(file_fd, fcntl.F_GETFL)
        _ = fcntl.fcntl(file_fd, fcntl.F_SETFL, flags & ~O_NONBLOCK_FLAG)
    chunks: list[bytes] = []
    total = 0
    while chunk := os.read(file_fd, _READ_CHUNK_BYTES):
        total += len(chunk)
        if total > DEFAULT_MAX_READ_BYTES:
            raise io_err("Python DSL file exceeded maximum readable byte limit")
        chunks.append(chunk)
    return b"".join(chunks)


def _open_and_read_leaf(parent_fd: int, root_dev: int, rel_path: SafeRelPath, leaf: str) -> bytes:
    _verify_parent_dir_mode(parent_fd)
    try:
        file_fd = os.open(leaf, READ_OPEN_FLAGS, dir_fd=parent_fd)
    except FileNotFoundError as exc:
        raise io_err("Python DSL file does not exist") from exc
    except OSError as exc:
        raise map_os_error(exc, str(rel_path)) from exc
    try:
        _verify_dsl_file_stat(os.fstat(file_fd), root_dev)
        return _read_fd_once(file_fd)
    except OSError as exc:
        raise map_os_error(exc, str(rel_path)) from exc
    finally:
        os.close(file_fd)


def read_confined_dsl_bytes(dsl_path: Path, project_root: Path) -> tuple[SafeRelPath, bytes]:
    """Read a Python DSL file once via O_NOFOLLOW dir_fd with owner/mode/link checks."""
    adapter = DirFdFilesystemAdapter()
    pinned = adapter.open_root(project_root, writable=False)
    try:
        rel_path = _resolve_confined_rel_path(dsl_path, Path(pinned.root_id.canonical_root))
        parts = tuple(str(rel_path).split("/"))
        parent_fd = descend_dir(pinned.require_fd(), pinned.root_id.dev, parts[:-1], create=False)
        if parent_fd is None:
            raise io_err("Python DSL directory does not exist under project_root")
        try:
            return rel_path, _open_and_read_leaf(parent_fd, pinned.root_id.dev, rel_path, parts[-1])
        finally:
            os.close(parent_fd)
    finally:
        adapter.close_root(pinned)


class _AuditLogger(Protocol):
    def warning(self, event: str, **kw: object) -> None: ...


def emit_dsl_audit_event(rel_path: SafeRelPath, digest: str, entrypoint: str | None) -> None:
    """Emit a single-line redacted JSON audit record to stderr before DSL execution."""
    writer = structlog.WriteLoggerFactory(file=sys.stderr)()
    vault = SecretVault()
    audit_logger = cast(
        "_AuditLogger",
        structlog.wrap_logger(
            writer,
            processors=[
                structlog.processors.TimeStamper(fmt="iso", utc=True),
                make_redaction_processor(vault),
                structlog.processors.JSONRenderer(sort_keys=True),
            ],
        ),
    )
    audit_logger.warning(
        "python_dsl_exec",
        rel_path=str(rel_path),
        sha256=digest,
        entrypoint=entrypoint or "default",
    )


__all__ = [
    "emit_dsl_audit_event",
    "io_err",
    "parse_python_spec_ref",
    "path_err",
    "read_confined_dsl_bytes",
]
