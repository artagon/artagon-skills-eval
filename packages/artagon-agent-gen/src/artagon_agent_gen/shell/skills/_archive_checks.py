"""Hardened path, policy, header, and bounded-stream checks for skill archives."""

from __future__ import annotations

import io
import stat
import struct
import zipfile
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Final, Literal, Protocol

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.primitives import FileMode, RawSafeRelPath, SafeRelPath
from artagon_agent_gen.domain.skills.scanner import find_forbidden_skill_path_components
from artagon_agent_gen.shims.paths import collision_key, validate_safe_rel_path

type ArchiveFormat = Literal["zip", "tar.gz"]

MAX_ARCHIVE_ENTRIES: Final[int] = 10_000
DEFAULT_MAX_UNCOMPRESSED_BYTES: Final[int] = 30 * 1024 * 1024
ARCHIVE_CHUNK_BYTES: Final[int] = 65_536
ZIP_FIXED_DATE_TIME: Final[tuple[int, int, int, int, int, int]] = (1980, 1, 1, 0, 0, 0)
TAR_FIXED_MTIME: Final[int] = 0

FORBIDDEN_ARCHIVE_FILENAMES: Final[frozenset[str]] = frozenset(
    {
        "hooks.json",
        "settings.json",
        "settings.local.json",
        "config.toml",
        ".mcp.json",
        "mcp.json",
        "mcp_config.json",
    }
)
FORBIDDEN_ARCHIVE_DIRS: Final[frozenset[str]] = frozenset({"hooks", "bin"})
_ZIP_LOCAL_HEADER_SIG: Final[bytes] = b"PK\x03\x04"
_ZIP_LOCAL_HEADER_FMT: Final[str] = "<4sHHHHHIIIHH"
_ZIP_LOCAL_HEADER_SIZE: Final[int] = struct.calcsize(_ZIP_LOCAL_HEADER_FMT)


@dataclass(frozen=True, slots=True, kw_only=True)
class ArchiveEntry:
    """Validated immutable file entry inside a deterministic skill archive."""

    rel_path: SafeRelPath
    payload: bytes
    mode: FileMode = 0o644


class ReadableByteStream(Protocol):
    """Minimal byte-stream protocol for chunked bounded archive reads."""

    def read(self, size: int, /) -> bytes: ...


class BoundedGzipReader(io.BufferedIOBase):
    """Read-only stream bounding total raw bytes decompressed from a gzip tar stream."""

    def __init__(self, inner: ReadableByteStream, *, max_bytes: int) -> None:
        super().__init__()
        self._inner = inner
        self._max_bytes = max_bytes
        self._read_total = 0

    def readable(self) -> bool:
        return True

    def read(self, size: int | None = -1) -> bytes:
        req = -1 if size is None else size
        to_read = ARCHIVE_CHUNK_BYTES if req < 0 else min(req, ARCHIVE_CHUNK_BYTES)
        chunk = self._inner.read(to_read)
        self._read_total += len(chunk)
        if self._read_total > self._max_bytes:
            raise DomainError(
                "Compressed archive stream exceeds maximum uncompressed byte budget",
                exit_code=ExitCode.POLICY,
                reason_code=ReasonCode.POLICY_VIOLATION,
            )
        return chunk


def validate_archive_member_path(raw_name: str, *, is_dir: bool) -> SafeRelPath:
    """Validate an archive entry path strictly through SafeRelPath confinement."""
    if not raw_name:
        raise DomainError(
            "Archive entry path must not be empty",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
        )
    candidate = raw_name[:-1] if (is_dir and raw_name.endswith("/")) else raw_name
    try:
        clean = validate_safe_rel_path(candidate)
    except ValueError as exc:
        raise DomainError(
            "Archive entry path failed confinement validation",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
        ) from exc
    return RawSafeRelPath(clean)


def check_archive_entry_policy(rel_path: SafeRelPath) -> None:
    """Reject executable config, hook, binary, or forbidden skill paths with ExitCode.POLICY."""
    rel_str = str(rel_path)
    parts = [part.casefold() for part in rel_str.split("/")]
    if parts[-1] in FORBIDDEN_ARCHIVE_FILENAMES:
        raise DomainError(
            "Archive entry targets a forbidden executable config or hook file",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )
    if any(part in FORBIDDEN_ARCHIVE_DIRS for part in parts):
        raise DomainError(
            "Archive entry targets a forbidden hooks/ or bin/ directory",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )
    if find_forbidden_skill_path_components(rel_str):
        raise DomainError(
            "Archive entry contains a forbidden skill bundle path component",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )


def check_archive_collision(rel_path: SafeRelPath, seen: set[tuple[int, int, str]]) -> None:
    """Reject duplicate or APFS/NFC-colliding archive paths."""
    key = collision_key(0, 0, str(rel_path))
    if key in seen:
        raise DomainError(
            "Duplicate or APFS/NFC-colliding entry in archive",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.PATH_COLLISION,
        )
    seen.add(key)


def clamp_archive_mode(rel_path: SafeRelPath, unix_mode: int) -> FileMode:
    """Clamp mode strictly to 0o755 (executable script under scripts/) or 0o644."""
    parts = str(rel_path).split("/")
    is_script = "scripts" in parts[:-1]
    return 0o755 if (is_script and (unix_mode & 0o111) != 0) else 0o644


def normalize_pack_bytes(payload: bytes) -> bytes:
    """Ensure UTF-8 text payloads are LF-only while preserving binary assets verbatim."""
    try:
        _ = payload.decode("utf-8")
    except UnicodeDecodeError:
        return payload
    return payload.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def read_bounded_stream(stream: ReadableByteStream, *, remaining_budget: int) -> bytes:
    """Read an archive member in fixed chunks, failing BEFORE full allocation on bombs."""
    buf = bytearray()
    while True:
        chunk = stream.read(ARCHIVE_CHUNK_BYTES)
        if not chunk:
            break
        if len(buf) + len(chunk) > remaining_budget:
            raise DomainError(
                "Archive exceeds maximum uncompressed byte budget",
                exit_code=ExitCode.POLICY,
                reason_code=ReasonCode.POLICY_VIOLATION,
            )
        buf.extend(chunk)
    return bytes(buf)


def _check_zip_unix_mode(info: zipfile.ZipInfo) -> int:
    if (info.flag_bits & 0x1) != 0:
        raise DomainError(
            "Encrypted ZIP archive entries are forbidden",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )
    unix_mode = info.external_attr >> 16
    if stat.S_ISLNK(unix_mode):
        raise DomainError(
            "Symlink entry in ZIP archive is forbidden",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.SYMLINK_REJECTED,
        )
    if unix_mode != 0 and stat.S_IFMT(unix_mode) not in (0, stat.S_IFREG, stat.S_IFDIR):
        raise DomainError(
            "Special file entry in ZIP archive is forbidden",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.SPECIAL_FILE_REJECTED,
        )
    return unix_mode


def check_archive_tree(entries: tuple[ArchiveEntry, ...]) -> None:
    files = {collision_key(0, 0, str(e.rel_path)) for e in entries}
    directories: dict[tuple[int, int, str], str] = {}
    for entry in entries:
        for parent in PurePosixPath(entry.rel_path).parents:
            key = collision_key(0, 0, str(parent))
            if key in files or directories.setdefault(key, str(parent)) != str(parent):
                raise DomainError(
                    "Archive directory path collision",
                    exit_code=ExitCode.PATH_SAFETY,
                    reason_code=ReasonCode.PATH_COLLISION,
                )


def _corrupt(message: str) -> DomainError:
    return DomainError(
        message, exit_code=ExitCode.VALIDATION, reason_code=ReasonCode.VALIDATION_FAILED
    )


def _check_zip_local_filename(
    archive_bytes: bytes,
    *,
    name_start: int,
    name_len: int,
    expected_name: str,
) -> None:
    if name_start + name_len > len(archive_bytes):
        raise _corrupt("ZIP local header filename length exceeds archive bounds")
    raw_name = archive_bytes[name_start : name_start + name_len]
    if b"\x00" in raw_name:
        raise DomainError(
            "ZIP local header filename contains forbidden NUL byte",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
        )
    if raw_name.decode("utf-8", errors="surrogateescape") != expected_name:
        raise _corrupt("ZIP local header filename mismatches central directory metadata")


def _check_zip_local_header(archive_bytes: bytes, info: zipfile.ZipInfo) -> None:
    offset = info.header_offset
    if offset < 0 or offset + _ZIP_LOCAL_HEADER_SIZE > len(archive_bytes):
        raise _corrupt("ZIP local header offset is out of bounds")
    header = struct.unpack(
        _ZIP_LOCAL_HEADER_FMT,
        archive_bytes[offset : offset + _ZIP_LOCAL_HEADER_SIZE],
    )
    sig, _, lfh_flags, method, _, _, lfh_crc, lfh_csize, lfh_usize, lfh_nlen, _ = header
    if sig != _ZIP_LOCAL_HEADER_SIG or method != info.compress_type:
        raise _corrupt("ZIP local header signature is invalid")
    if (lfh_flags & 0x1) != 0:
        raise DomainError(
            "Encrypted ZIP archive entries are forbidden",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )
    _check_zip_local_filename(
        archive_bytes,
        name_start=offset + _ZIP_LOCAL_HEADER_SIZE,
        name_len=lfh_nlen,
        expected_name=info.filename,
    )
    if (lfh_flags & 0x8) == 0 and (
        lfh_usize != info.file_size or lfh_csize != info.compress_size or lfh_crc != info.CRC
    ):
        raise _corrupt("ZIP local header fields mismatch central directory metadata")


def verify_zip_entry_headers(archive_bytes: bytes, info: zipfile.ZipInfo) -> int:
    """Verify ZIP encryption flags, unix mode safety, and local-vs-central header parity."""
    if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        raise DomainError(
            "Unsupported ZIP compression method",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )
    unix_mode = _check_zip_unix_mode(info)
    _check_zip_local_header(archive_bytes, info)
    return unix_mode


__all__ = [
    "ARCHIVE_CHUNK_BYTES",
    "DEFAULT_MAX_UNCOMPRESSED_BYTES",
    "FORBIDDEN_ARCHIVE_DIRS",
    "FORBIDDEN_ARCHIVE_FILENAMES",
    "MAX_ARCHIVE_ENTRIES",
    "TAR_FIXED_MTIME",
    "ZIP_FIXED_DATE_TIME",
    "ArchiveEntry",
    "ArchiveFormat",
    "BoundedGzipReader",
    "ReadableByteStream",
    "check_archive_collision",
    "check_archive_entry_policy",
    "clamp_archive_mode",
    "normalize_pack_bytes",
    "read_bounded_stream",
    "validate_archive_member_path",
    "verify_zip_entry_headers",
]
