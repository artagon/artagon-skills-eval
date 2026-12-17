"""Compose deterministic APM package records from confined package inputs."""

from __future__ import annotations

from pathlib import Path

from pydantic import ValidationError

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.primitives import RawPortableSkillName
from artagon_agent_gen.domain.skills.apm import ApmManifest
from artagon_agent_gen.ports.filesystem import FilesystemPort
from artagon_agent_gen.shell.loaders.skills import load_apm_manifest
from artagon_agent_gen.shell.skills._archive_checks import ArchiveEntry, check_archive_entry_policy
from artagon_agent_gen.shell.skills._common import SkillCompileResult
from artagon_agent_gen.shell.skills.apm_emitter import (
    build_apm_exports_manifest,
    build_apm_lockfile_v4,
    compute_export_record,
    emit_apm_exports,
    emit_apm_lockfile,
    emit_apm_manifest,
)
from artagon_agent_gen.shims.glob import match_glob


def _includes(spec: ApmManifest) -> tuple[str, ...]:
    return spec.includes if isinstance(spec.includes, tuple) else ("skills",)


def _included(path: str, includes: tuple[str, ...]) -> bool:
    return any(match_glob(path, pattern) or path.startswith(pattern + "/") for pattern in includes)


def _compile_apm(
    spec: ApmManifest, files: tuple[ArchiveEntry, ...], *, apm_version: str = "0.29.0"
) -> SkillCompileResult:
    includes = _includes(spec)
    chosen = tuple(entry for entry in files if _included(str(entry.rel_path), includes))
    manifest = emit_apm_manifest(spec)
    lock = build_apm_lockfile_v4(
        package_name=str(spec.name),
        apm_version=apm_version,
        tree_entries=[(entry.rel_path, entry.payload) for entry in chosen],
    )
    lock_art = emit_apm_lockfile(lock, package_name=str(spec.name))
    names = {
        RawPortableSkillName(Path(e.rel_path).parent.name)
        for e in chosen
        if Path(e.rel_path).name == "SKILL.md"
    }
    exports = build_apm_exports_manifest(
        package_name=spec.name,
        package_version=spec.version,
        apm_version=apm_version,
        targets=spec.targets or (spec.target or "agent-skills",),
        includes=includes,
        skills=tuple(names),
        package_files=[
            compute_export_record(entry.rel_path, "skill", entry.payload, mode=entry.mode)
            for entry in chosen
        ],
        provenance_files=[
            compute_export_record(manifest.rel_path, "manifest", manifest.content),
            compute_export_record(lock_art.rel_path, "lock", lock_art.content),
        ],
    )
    return SkillCompileResult(artifacts=(manifest, lock_art, emit_apm_exports(exports)))


def compile_apm(
    spec: ApmManifest, files: tuple[ArchiveEntry, ...], *, apm_version: str = "0.29.0"
) -> SkillCompileResult:
    try:
        return _compile_apm(spec, files, apm_version=apm_version)
    except ValidationError as exc:
        raise DomainError(
            "APM package contents do not satisfy the export schema",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        ) from exc


def load_and_compile_apm(path: Path, fs: FilesystemPort) -> SkillCompileResult:
    manifest_path = path / "apm.yml" if path.is_dir() else path
    spec = load_apm_manifest(manifest_path, fs=fs)
    root = fs.open_root(manifest_path.parent)
    try:
        files: list[ArchiveEntry] = []
        for rel in fs.list_regular_files(root):
            if str(rel) in {manifest_path.name, "apm.yml", "apm.lock.yaml", "apm.exports.json"}:
                continue
            if not _included(str(rel), _includes(spec)):
                continue
            check_archive_entry_policy(rel)
            snapshot = fs.read_regular_snapshot(root, rel)
            if snapshot.content is None:
                raise DomainError(
                    "APM input disappeared",
                    exit_code=ExitCode.IO_CONFIG,
                    reason_code=ReasonCode.IO_CONFIG_ERROR,
                )
            files.append(
                ArchiveEntry(rel_path=rel, payload=snapshot.content, mode=snapshot.mode or 0o644)
            )
        return compile_apm(spec, tuple(files))
    finally:
        fs.close_root(root)
