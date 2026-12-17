"""Bomb- and slip-proof stdlib .zip and .tar.gz skill archive packer and unpacker."""

from __future__ import annotations

import gzip
import hashlib
import io
import stat
import tarfile
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import assert_never

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.primitives import FileMode, RawSha256Hex, SafeRelPath, Sha256Hex
from artagon_agent_gen.domain.skills.diagnostics import SkillComplianceProfile
from artagon_agent_gen.ports.filesystem import ConfinedRoot, FilesystemPort, WriteEntry
from artagon_agent_gen.shell.fs import DirFdFilesystemAdapter, assert_no_path_collisions
from artagon_agent_gen.shell.skills._archive_checks import (
    DEFAULT_MAX_UNCOMPRESSED_BYTES,
    MAX_ARCHIVE_ENTRIES,
    TAR_FIXED_MTIME,
    ZIP_FIXED_DATE_TIME,
    ArchiveEntry,
    ArchiveFormat,
    check_archive_collision,
    check_archive_entry_policy,
    check_archive_tree,
    clamp_archive_mode,
    normalize_pack_bytes,
    validate_archive_member_path,
)
from artagon_agent_gen.shell.skills._archive_unpack import (
    extract_targz_entries,
    extract_zip_entries,
)
from artagon_agent_gen.shell.skills._common import CompiledSkillArtifact
from artagon_agent_gen.shims.glob import match_glob


@dataclass(frozen=True, slots=True, kw_only=True)
class ArchivePackResult:
    """Deterministic archive packing result carrying archive bytes and SHA-256."""

    archive_format: ArchiveFormat
    archive_bytes: bytes
    sha256: Sha256Hex
    entries: tuple[SafeRelPath, ...]
    total_uncompressed_bytes: int

    def to_summary_dict(self) -> dict[str, object]:
        return {
            "archive_format": self.archive_format,
            "archive_bytes": len(self.archive_bytes),
            "sha256": str(self.sha256),
            "entry_count": len(self.entries),
            "total_uncompressed_bytes": self.total_uncompressed_bytes,
            "entries": [str(path) for path in self.entries],
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class ArchiveUnpackResult:
    """Deterministic hardened archive extraction summary."""

    archive_format: ArchiveFormat
    written: tuple[SafeRelPath, ...]
    total_uncompressed_bytes: int

    def to_summary_dict(self) -> dict[str, object]:
        return {
            "archive_format": self.archive_format,
            "entry_count": len(self.written),
            "total_uncompressed_bytes": self.total_uncompressed_bytes,
            "written": [str(path) for path in self.written],
        }


def _prepare_pack_entries(entries: Sequence[ArchiveEntry]) -> tuple[ArchiveEntry, ...]:
    seen: set[tuple[int, int, str]] = set()
    cleaned: list[ArchiveEntry] = []
    for entry in entries:
        safe_path = validate_archive_member_path(str(entry.rel_path), is_dir=False)
        check_archive_entry_policy(safe_path)
        check_archive_collision(safe_path, seen)
        clamped = clamp_archive_mode(safe_path, entry.mode)
        normalized = normalize_pack_bytes(entry.payload)
        cleaned.append(ArchiveEntry(rel_path=safe_path, payload=normalized, mode=clamped))
    return tuple(sorted(cleaned, key=lambda item: str(item.rel_path)))


def _pack_zip_entries(entries: Sequence[ArchiveEntry]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for entry in entries:
            zinfo = zipfile.ZipInfo(filename=str(entry.rel_path), date_time=ZIP_FIXED_DATE_TIME)
            zinfo.compress_type = zipfile.ZIP_DEFLATED
            zinfo.create_system = 3
            zinfo.external_attr = (stat.S_IFREG | entry.mode) << 16
            zf.writestr(zinfo, entry.payload)
    return buf.getvalue()


def _pack_targz_entries(entries: Sequence[ArchiveEntry]) -> bytes:
    buf = io.BytesIO()
    with (
        gzip.GzipFile(filename="", mode="wb", fileobj=buf, mtime=0, compresslevel=9) as gz,
        tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as tf,
    ):
        for entry in entries:
            info = tarfile.TarInfo(name=str(entry.rel_path))
            info.type = tarfile.REGTYPE
            info.size = len(entry.payload)
            info.mode = entry.mode
            info.mtime = TAR_FIXED_MTIME
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            tf.addfile(info, io.BytesIO(entry.payload))
    return buf.getvalue()


def pack_skill_entries(
    entries: Sequence[ArchiveEntry],
    *,
    archive_format: ArchiveFormat = "zip",
) -> ArchivePackResult:
    """Pack validated entries into a deterministic .zip or .tar.gz archive."""
    ordered = _prepare_pack_entries(entries)
    match archive_format:
        case "zip":
            raw = _pack_zip_entries(ordered)
        case "tar.gz":
            raw = _pack_targz_entries(ordered)
        case _:
            assert_never(archive_format)
    total = sum(len(item.payload) for item in ordered)
    return ArchivePackResult(
        archive_format=archive_format,
        archive_bytes=raw,
        sha256=RawSha256Hex(hashlib.sha256(raw).hexdigest()),
        entries=tuple(item.rel_path for item in ordered),
        total_uncompressed_bytes=total,
    )


def _pack_exclusions(profile: SkillComplianceProfile, exclude: Sequence[str]) -> Sequence[str]:
    return (*exclude, "evals/**") if profile is SkillComplianceProfile.UPLOAD else exclude


def pack_skill_artifacts(
    artifacts: Sequence[CompiledSkillArtifact],
    *,
    archive_format: ArchiveFormat = "zip",
    prefix: str | None = None,
    exclude: Sequence[str] = (),
    profile: SkillComplianceProfile = SkillComplianceProfile.PORTABLE,
) -> ArchivePackResult:
    """Pack compiled skill artifacts into a deterministic .zip or .tar.gz archive."""
    entries: list[ArchiveEntry] = []
    clean_prefix = validate_archive_member_path(prefix, is_dir=True) if prefix is not None else None
    patterns = _pack_exclusions(profile, exclude)
    for art in artifacts:
        # Exclusions are relative to the individual skill, before adding an archive prefix.
        _, _, relative = str(art.rel_path).partition(f"/{art.skill_name}/")
        if any(match_glob(relative or str(art.rel_path), pat) for pat in patterns):
            continue
        name = f"{clean_prefix}/{art.rel_path}" if clean_prefix else str(art.rel_path)
        safe_path = validate_archive_member_path(name, is_dir=False)
        entries.append(ArchiveEntry(rel_path=safe_path, payload=art.content, mode=art.mode))
    return pack_skill_entries(entries, archive_format=archive_format)


def pack_skill_archive(
    source_root: ConfinedRoot,
    *,
    fs: FilesystemPort,
    archive_format: ArchiveFormat = "zip",
    prefix: str | None = None,
    exclude: Sequence[str] = (),
    profile: SkillComplianceProfile = SkillComplianceProfile.PORTABLE,
) -> ArchivePackResult:
    """Pack a confined on-disk skill root into a deterministic .zip or .tar.gz archive."""
    clean_prefix = validate_archive_member_path(prefix, is_dir=True) if prefix is not None else None
    entries: list[ArchiveEntry] = []
    patterns = _pack_exclusions(profile, exclude)
    for rel in fs.list_regular_files(source_root):
        if any(match_glob(str(rel), pat) for pat in patterns):
            continue
        snap = fs.read_regular_snapshot(source_root, rel)
        if snap.content is None:
            raise DomainError(
                "Archive input disappeared",
                exit_code=ExitCode.IO_CONFIG,
                reason_code=ReasonCode.IO_CONFIG_ERROR,
            )
        mode: FileMode = snap.mode if snap.mode is not None else 0o644
        target_name = f"{clean_prefix}/{rel}" if clean_prefix is not None else str(rel)
        safe_path = validate_archive_member_path(target_name, is_dir=False)
        entries.append(ArchiveEntry(rel_path=safe_path, payload=snap.content, mode=mode))
    return pack_skill_entries(entries, archive_format=archive_format)


def pack_skill_dir(
    root_path: Path,
    *,
    archive_format: ArchiveFormat = "zip",
    fs: FilesystemPort | None = None,
    prefix: str | None = None,
    exclude: Sequence[str] = (),
    profile: SkillComplianceProfile = SkillComplianceProfile.PORTABLE,
) -> ArchivePackResult:
    """Open root_path confined via FilesystemPort and pack into a deterministic archive."""
    adapter: FilesystemPort = DirFdFilesystemAdapter() if fs is None else fs
    root = adapter.open_root(root_path, writable=False)
    try:
        return pack_skill_archive(
            root,
            fs=adapter,
            archive_format=archive_format,
            prefix=prefix,
            exclude=exclude,
            profile=profile,
        )
    finally:
        adapter.close_root(root)


def extract_entries(
    data: bytes,
    fmt: ArchiveFormat,
    *,
    max_entries: int = MAX_ARCHIVE_ENTRIES,
    max_uncompressed_bytes: int = DEFAULT_MAX_UNCOMPRESSED_BYTES,
) -> tuple[ArchiveEntry, ...]:
    extractors = {"zip": extract_zip_entries, "tar.gz": extract_targz_entries}
    entries = extractors[fmt](
        data, max_entries=max_entries, max_uncompressed_bytes=max_uncompressed_bytes
    )
    check_archive_tree(entries)
    return entries


def unpack_skill_archive(
    archive_bytes: bytes,
    dest_root: ConfinedRoot,
    *,
    archive_format: ArchiveFormat,
    fs: FilesystemPort,
    max_entries: int = MAX_ARCHIVE_ENTRIES,
    max_uncompressed_bytes: int = DEFAULT_MAX_UNCOMPRESSED_BYTES,
) -> ArchiveUnpackResult:
    """Extract .zip or .tar.gz entry-by-entry strictly through SafeRelPath and FilesystemPort."""
    entries = extract_entries(
        archive_bytes,
        archive_format,
        max_entries=max_entries,
        max_uncompressed_bytes=max_uncompressed_bytes,
    )
    assert_no_path_collisions([(dest_root.root_id, entry.rel_path) for entry in entries])
    written: list[SafeRelPath] = []
    for entry in entries:
        current = fs.read_regular_snapshot(dest_root, entry.rel_path)
        _ = fs.write_atomic_cas(
            dest_root,
            WriteEntry(
                rel_path=entry.rel_path,
                payload=entry.payload,
                mode=entry.mode,
                expected_snapshot=current,
            ),
        )
        written.append(entry.rel_path)
    total = sum(len(entry.payload) for entry in entries)
    return ArchiveUnpackResult(
        archive_format=archive_format,
        written=tuple(written),
        total_uncompressed_bytes=total,
    )


__all__ = [
    "DEFAULT_MAX_UNCOMPRESSED_BYTES",
    "MAX_ARCHIVE_ENTRIES",
    "ArchiveEntry",
    "ArchiveFormat",
    "ArchivePackResult",
    "ArchiveUnpackResult",
    "pack_skill_archive",
    "pack_skill_artifacts",
    "pack_skill_dir",
    "pack_skill_entries",
    "unpack_skill_archive",
]
