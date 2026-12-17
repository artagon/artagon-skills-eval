"""Internal entry-by-entry hardened ZIP and tar.gz skill archive extractors."""

from __future__ import annotations

import gzip
import io
import tarfile
import zipfile
import zlib
from pathlib import Path
from typing import IO, cast

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.primitives import RawSafeRelPath, SafeRelPath
from artagon_agent_gen.ports.filesystem import (
    ConfinedRoot,
    ExistingFileSnapshot,
    PinnedRootId,
    WriteEntry,
)
from artagon_agent_gen.shell.skills._archive_checks import (
    ArchiveEntry,
    BoundedGzipReader,
    ReadableByteStream,
    check_archive_collision,
    check_archive_entry_policy,
    clamp_archive_mode,
    read_bounded_stream,
    validate_archive_member_path,
    verify_zip_entry_headers,
)


def _policy(message: str) -> DomainError:
    return DomainError(message, exit_code=ExitCode.POLICY, reason_code=ReasonCode.POLICY_VIOLATION)


def _read_single_zip_member(
    zf: zipfile.ZipFile,
    archive_bytes: bytes,
    info: zipfile.ZipInfo,
    *,
    seen: set[tuple[int, int, str]],
    remaining_budget: int,
) -> ArchiveEntry | None:
    unix_mode = verify_zip_entry_headers(archive_bytes, info)
    if info.is_dir():
        safe_dir = validate_archive_member_path(info.filename, is_dir=True)
        check_archive_entry_policy(safe_dir)
        if info.file_size != 0:
            raise DomainError(
                "ZIP directory entry declares non-zero payload size",
                exit_code=ExitCode.VALIDATION,
                reason_code=ReasonCode.VALIDATION_FAILED,
            )
        return None
    safe_path = validate_archive_member_path(info.filename, is_dir=False)
    check_archive_entry_policy(safe_path)
    check_archive_collision(safe_path, seen)
    if info.file_size < 0 or info.file_size > remaining_budget:
        raise _policy("ZIP archive exceeds maximum uncompressed byte budget")
    with zf.open(info, "r") as stream:
        data = read_bounded_stream(stream, remaining_budget=remaining_budget)
    if len(data) != info.file_size or (zlib.crc32(data) & 0xFFFFFFFF) != info.CRC:
        raise DomainError(
            "ZIP entry payload mismatches header size or CRC",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    return ArchiveEntry(
        rel_path=safe_path,
        payload=data,
        mode=clamp_archive_mode(safe_path, unix_mode),
    )


def extract_zip_entries(
    archive_bytes: bytes,
    *,
    max_entries: int,
    max_uncompressed_bytes: int,
) -> tuple[ArchiveEntry, ...]:
    """Validate and extract all regular ZIP entries into memory under strict byte/entry caps."""
    if len(archive_bytes) > max_uncompressed_bytes + max_entries * 1024 + 65_536:
        raise _policy("ZIP archive exceeds input byte budget")
    try:
        with zipfile.ZipFile(io.BytesIO(archive_bytes), mode="r") as zf:
            infos = zf.infolist()
            if len(infos) > max_entries:
                raise _policy("ZIP archive exceeds maximum entry count")
            seen: set[tuple[int, int, str]] = set()
            entries: list[ArchiveEntry] = []
            total = 0
            for info in infos:
                entry = _read_single_zip_member(
                    zf,
                    archive_bytes,
                    info,
                    seen=seen,
                    remaining_budget=max_uncompressed_bytes - total,
                )
                if entry is not None:
                    total += len(entry.payload)
                    entries.append(entry)
            return tuple(entries)
    except NotImplementedError as exc:
        raise _policy("Unsupported ZIP entry feature") from exc
    except (zipfile.BadZipFile, zlib.error, EOFError, OSError, UnicodeError) as exc:
        raise DomainError(
            "Invalid or corrupted ZIP archive",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        ) from exc


class _RegularTarInfo(tarfile.TarInfo):
    # Sparse formats interpret metadata inside tarfile before yielding a member.
    @staticmethod
    def _reject_sparse(*_args: object) -> None:
        raise _policy("Sparse tar entries are forbidden")

    _proc_gnusparse_00 = _reject_sparse
    _proc_gnusparse_01 = _reject_sparse
    _proc_gnusparse_10 = _reject_sparse
    _proc_sparse = _reject_sparse


def _check_pax_headers(member: tarfile.TarInfo) -> None:
    allowed = {"path", "size", "mtime", "linkpath"}
    ignored = {"atime", "ctime", "uid", "gid", "uname", "gname", "comment"}
    for key in member.pax_headers:
        if (
            key in allowed
            or key in ignored
            or key.startswith(("SCHILY.xattr.", "LIBARCHIVE.xattr."))
        ):
            continue
        raise _policy("Unsupported tar extended header")


def _check_tar_member_type(member: tarfile.TarInfo) -> bool:
    """Return True if member is a directory to skip, False if regular file, else raise."""
    _check_pax_headers(member)
    if member.issym():
        raise DomainError(
            "Symlink entry in tar archive is forbidden",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.SYMLINK_REJECTED,
        )
    if member.islnk():
        raise DomainError(
            "Hardlink entry in tar archive is forbidden",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.HARDLINK_REJECTED,
        )
    if member.isdir():
        safe_dir = validate_archive_member_path(member.name, is_dir=True)
        check_archive_entry_policy(safe_dir)
        return True
    if not member.isreg():
        raise DomainError(
            "Special file entry in tar archive is forbidden",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.SPECIAL_FILE_REJECTED,
        )
    return False


def _read_single_tar_member(
    tf: tarfile.TarFile,
    member: tarfile.TarInfo,
    *,
    seen: set[tuple[int, int, str]],
    remaining_budget: int,
) -> ArchiveEntry | None:
    if _check_tar_member_type(member):
        return None
    safe_path = validate_archive_member_path(member.name, is_dir=False)
    check_archive_entry_policy(safe_path)
    check_archive_collision(safe_path, seen)
    if member.size < 0 or member.size > remaining_budget:
        raise _policy("Tar archive exceeds maximum uncompressed byte budget")
    extracted = tf.extractfile(member)
    if extracted is None:
        raise DomainError(
            "Tar regular file member has no readable payload stream",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    data = read_bounded_stream(extracted, remaining_budget=remaining_budget)
    if len(data) != member.size:
        raise DomainError(
            "Tar member payload length mismatches header size",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    return ArchiveEntry(
        rel_path=safe_path,
        payload=data,
        mode=clamp_archive_mode(safe_path, member.mode),
    )


def _drain_tar_padding(stream: ReadableByteStream) -> None:
    # Read through tarfile's buffered stream, including bytes it already read ahead.
    nonzero = False
    while chunk := stream.read(65_536):
        nonzero |= bool(chunk.strip(b"\x00"))
    if nonzero:
        raise DomainError(
            "Unexpected data after TAR EOF",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )


def extract_targz_entries(
    archive_bytes: bytes,
    *,
    max_entries: int,
    max_uncompressed_bytes: int,
) -> tuple[ArchiveEntry, ...]:
    """Stream-extract regular tar.gz members under strict entry, type, path, and byte caps."""
    stream_cap = max_uncompressed_bytes + (max_entries * 1024) + 65_536
    if len(archive_bytes) > stream_cap:
        raise _policy("Compressed archive exceeds input budget")
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(archive_bytes), mode="rb") as gz:
            bounded = cast("IO[bytes]", BoundedGzipReader(gz, max_bytes=stream_cap))
            with tarfile.open(fileobj=bounded, mode="r|", tarinfo=_RegularTarInfo) as tf:
                seen: set[tuple[int, int, str]] = set()
                entries: list[ArchiveEntry] = []
                total = 0
                for count, member in enumerate(tf, start=1):
                    if count > max_entries:
                        raise _policy("Tar archive exceeds maximum entry count")
                    entry = _read_single_tar_member(
                        tf,
                        member,
                        seen=seen,
                        remaining_budget=max_uncompressed_bytes - total,
                    )
                    if entry is not None:
                        total += len(entry.payload)
                        entries.append(entry)
                _drain_tar_padding(tf.fileobj)
            return tuple(entries)
    except (tarfile.TarError, gzip.BadGzipFile, zlib.error, EOFError, OSError, ValueError) as exc:
        raise DomainError(
            "Invalid or corrupted tar.gz archive",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        ) from exc


class ArchiveFiles:
    """Read-only filesystem view used by the ordinary skill validator."""

    def __init__(self, entries: tuple[ArchiveEntry, ...], prefix: str) -> None:
        self.root_id = PinnedRootId(dev=0, ino=0, canonical_root="archive")
        self.files = {
            RawSafeRelPath(str(e.rel_path).removeprefix(prefix)): e
            for e in entries
            if str(e.rel_path).startswith(prefix)
        }

    writable = is_closed = False

    def open_root(self, path: Path, *, writable: bool = False) -> ConfinedRoot:
        del path
        if writable:
            raise PermissionError("Archive view is read-only")
        return self

    def read_regular_snapshot(
        self, root: ConfinedRoot, rel_path: SafeRelPath
    ) -> ExistingFileSnapshot:
        del root
        entry = self.files.get(rel_path)
        if entry is None:
            return ExistingFileSnapshot(rel_path=rel_path, exists=False)
        return ExistingFileSnapshot(
            rel_path=rel_path, exists=True, content=entry.payload, mode=entry.mode
        )

    def list_regular_files(
        self, root: ConfinedRoot, rel_dir: SafeRelPath | None = None
    ) -> tuple[SafeRelPath, ...]:
        del root
        prefix = f"{rel_dir}/" if rel_dir else ""
        return tuple(sorted(path for path in self.files if path.startswith(prefix)))

    def write_atomic_cas(self, root: ConfinedRoot, entry: WriteEntry) -> ExistingFileSnapshot:
        del root, entry
        raise PermissionError("Archive view is read-only")

    def close_root(self, root: ConfinedRoot) -> None:
        del root
