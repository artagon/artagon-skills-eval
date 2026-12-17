"""Pure CLI support helpers for target parsing, archive format, and confined dir I/O."""

from __future__ import annotations

import os
from pathlib import Path

from artagon_agent_gen.domain.config.drift import DriftEntry, DriftKind, DriftReport
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import HarnessId, parse_harness_id
from artagon_agent_gen.domain.harnesses.registry import HARNESS_REGISTRY
from artagon_agent_gen.domain.hooks.models import OperatorTrustContext
from artagon_agent_gen.domain.primitives import RawSafeRelPath
from artagon_agent_gen.domain.skills.diagnostics import (
    SkillComplianceProfile,
    SkillValidationReport,
)
from artagon_agent_gen.ports.filesystem import FilesystemPort, WriteReport
from artagon_agent_gen.shell._fs_ops import descend_dir
from artagon_agent_gen.shell.bootstrap import AppContext, open_confined_root
from artagon_agent_gen.shell.fs import DirFdConfinedRoot, DirFdWriteRoot
from artagon_agent_gen.shell.loaders.skills import load_skill_bundle
from artagon_agent_gen.shell.skills._archive_checks import ArchiveFormat
from artagon_agent_gen.shell.skills._archive_unpack import ArchiveFiles
from artagon_agent_gen.shell.skills._cli_format import parse_archive_format
from artagon_agent_gen.shell.skills._common import SkillCompileResult
from artagon_agent_gen.shell.skills.archive import (
    ArchiveEntry,
    ArchivePackResult,
    ArchiveUnpackResult,
    extract_entries,
    pack_skill_artifacts,
    pack_skill_dir,
    unpack_skill_archive,
)
from artagon_agent_gen.shell.skills.compiler import (
    check_skill_bundle,
    compile_skill_bundle,
    write_skill_bundle,
)
from artagon_agent_gen.shell.skills.emitter import emit_skill_for_harness
from artagon_agent_gen.shell.skills.validator import validate_skill_dir
from artagon_agent_gen.shims.paths import validate_safe_rel_path


def parse_skill_targets(raw: str | None) -> tuple[HarnessId, ...] | None:
    """Parse a comma-separated skill target list into unique skill-capable HarnessIds."""
    if raw is None or not raw.strip():
        return None
    parsed: list[HarnessId] = []
    for token in raw.split(","):
        cleaned = token.strip()
        if not cleaned:
            continue
        try:
            resolved = parse_harness_id(cleaned)
        except ValueError as exc:
            raise DomainError(
                "Unknown or unsupported skill target",
                exit_code=ExitCode.VALIDATION,
                reason_code=ReasonCode.UNKNOWN_TARGET,
            ) from exc
        if not HARNESS_REGISTRY[resolved].supports_surface("skills"):
            raise DomainError(
                "Target harness does not support Agent Skills",
                exit_code=ExitCode.VALIDATION,
                reason_code=ReasonCode.UNKNOWN_TARGET,
            )
        if resolved not in parsed:
            parsed.append(resolved)
    return tuple(parsed) if parsed else None


def _split_existing_ancestor(path: Path) -> tuple[Path, tuple[str, ...]]:
    norm = Path(os.path.abspath(path))
    tail: list[str] = []
    cur = norm
    while not cur.exists() and not cur.is_symlink():
        parent = cur.parent
        if parent == cur:
            break
        tail.append(cur.name)
        cur = parent
    return cur, tuple(reversed(tail))


def _ensure_dir_confined(output_dir: Path, app_ctx: AppContext) -> None:
    base_dir, tail = _split_existing_ancestor(output_dir)
    if not tail:
        return
    try:
        _ = RawSafeRelPath(validate_safe_rel_path("/".join(tail)))
    except ValueError as exc:
        raise DomainError(
            "Output path contains invalid relative segments",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
        ) from exc
    with open_confined_root(app_ctx, base_dir, writable=True) as root:
        if not isinstance(root, DirFdConfinedRoot):
            raise DomainError(
                "Incompatible ConfinedRoot implementation for directory creation",
                exit_code=ExitCode.IO_CONFIG,
                reason_code=ReasonCode.IO_CONFIG_ERROR,
            )
        created_fd = descend_dir(root.require_fd(), root.root_id.dev, tail, create=True)
        if created_fd is not None:
            os.close(created_fd)


def write_skill_result_to_dir(
    result: SkillCompileResult,
    output_dir: Path,
    app_ctx: AppContext,
) -> WriteReport:
    """Write compiled skill artifacts atomically under output_dir via ConfinedRoot."""
    _ensure_dir_confined(output_dir, app_ctx)
    with open_confined_root(app_ctx, output_dir, writable=True) as root:
        report = write_skill_bundle(result, root, app_ctx.fs)
    if report.error is not None:
        raise report.error
    return report


def check_skill_result_in_dir(
    result: SkillCompileResult,
    output_dir: Path,
    app_ctx: AppContext,
) -> DriftReport:
    """Verify compiled skill artifacts strictly read-only without creating missing dirs."""
    if not output_dir.exists() and not output_dir.is_symlink():
        base_dir, _ = _split_existing_ancestor(output_dir)
        with open_confined_root(app_ctx, base_dir, writable=False):
            pass
        missing = tuple(
            DriftEntry(
                rel_path=art.rel_path,
                kind=DriftKind.MISSING,
                is_secret_bearing=art.is_secret_bearing,
                expected_sha256=art.sha256,
                expected_mode=art.mode,
            )
            for art in result.artifacts
        )
        return DriftReport(entries=missing)
    with open_confined_root(app_ctx, output_dir, writable=False) as root:
        return check_skill_bundle(result, root, app_ctx.fs)


def pack_dir_or_spec(
    source: Path,
    *,
    archive_format: ArchiveFormat,
    targets: tuple[HarnessId, ...] | None,
    trust: OperatorTrustContext,
    fs: FilesystemPort,
    prefix: str | None = None,
    exclude: tuple[str, ...] = (),
    profile: SkillComplianceProfile = SkillComplianceProfile.PORTABLE,
) -> ArchivePackResult:
    """Pack an on-disk skill directory OR a compiled SkillBundle spec into an archive."""
    if source.is_symlink():
        raise DomainError(
            "Symlink source path is forbidden for skill packing",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.SYMLINK_REJECTED,
        )
    if source.is_dir():
        return pack_skill_dir(
            source,
            archive_format=archive_format,
            fs=fs,
            prefix=prefix,
            exclude=exclude,
            profile=profile,
        )
    bundle = load_skill_bundle(source, fs=fs)
    compiled = compile_skill_bundle(bundle, targets=targets, trust=trust)
    return pack_skill_artifacts(
        compiled.artifacts,
        archive_format=archive_format,
        prefix=prefix,
        exclude=exclude,
        profile=profile,
    )


def _archive_input(path: Path, app_ctx: AppContext) -> tuple[bytes, ArchiveFormat, str]:
    with open_confined_root(app_ctx, path.parent) as root:
        snap = app_ctx.fs.read_regular_snapshot(root, RawSafeRelPath(path.name))
    if snap.content is None:
        raise DomainError(
            "Archive input does not exist",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.IO_CONFIG_ERROR,
        )
    for suffix, fmt in ((".tar.gz", "tar.gz"), (".tgz", "tar.gz"), (".zip", "zip")):
        if path.name.lower().endswith(suffix):
            return snap.content, parse_archive_format(fmt), path.name[: -len(suffix)]
    raise DomainError(
        "Unsupported archive suffix",
        exit_code=ExitCode.VALIDATION,
        reason_code=ReasonCode.VALIDATION_FAILED,
    )


def _skill_parents(entries: tuple[ArchiveEntry, ...]) -> list[str]:
    parents = {
        str(Path(e.rel_path).parent)
        for e in entries
        if Path(e.rel_path).name.casefold() == "skill.md"
    }
    if not parents or "." in parents:
        return [""]
    return sorted(p for p in parents if parents.isdisjoint(map(str, Path(p).parents)))


def _validate_entries(
    entries: tuple[ArchiveEntry, ...], fallback: str, profile: SkillComplianceProfile
) -> list[SkillValidationReport]:
    # A skill's nested resources are validated once under the topmost SKILL.md.
    parents = _skill_parents(entries)
    return [
        validate_skill_dir(
            Path(parent or fallback),
            profile=profile,
            fs=ArchiveFiles(entries, parent + "/" if parent else ""),
        )
        for parent in parents
    ]


def validate_path(
    path: Path, profile: SkillComplianceProfile, recursive: bool, app_ctx: AppContext
) -> list[SkillValidationReport]:
    if path.is_dir():
        if recursive:
            with open_confined_root(app_ctx, path) as root:
                parents = sorted(
                    {
                        Path(p).parent
                        for p in app_ctx.fs.list_regular_files(root)
                        if Path(p).name.casefold() == "skill.md"
                    }
                )
            if parents:
                return [
                    validate_skill_dir(path / p, profile=profile, fs=app_ctx.fs) for p in parents
                ]
        return [validate_skill_dir(path, profile=profile, fs=app_ctx.fs)]
    if path.suffix.lower() in {".json", ".yml", ".yaml"}:
        bundle = load_skill_bundle(path, fs=app_ctx.fs)
        reports: list[SkillValidationReport] = []
        for skill in bundle.skills:
            compiled = emit_skill_for_harness(skill, harness=HarnessId.AGENT_SKILLS)
            entries = tuple(
                ArchiveEntry(rel_path=a.rel_path, payload=a.content, mode=a.mode)
                for a in compiled.artifacts
            )
            reports.extend(_validate_entries(entries, str(skill.frontmatter.name), profile))
        return reports
    data, fmt, fallback = _archive_input(path, app_ctx)
    return _validate_entries(extract_entries(data, fmt), fallback, profile)


def unpack_to_dir(
    path: Path, output_dir: Path, profile: SkillComplianceProfile | None, app_ctx: AppContext
) -> ArchiveUnpackResult:
    data, fmt, fallback = _archive_input(path, app_ctx)
    # Validate the immutable input before opening or creating any destination.
    entries = extract_entries(data, fmt)
    if profile is not None and not all(r.ok for r in _validate_entries(entries, fallback, profile)):
        raise DomainError(
            "Archive failed skill profile validation",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    _ensure_dir_confined(output_dir, app_ctx)
    with open_confined_root(app_ctx, output_dir, writable=True) as root:
        if not isinstance(root, DirFdWriteRoot):
            raise DomainError(
                "Writable confined root required",
                exit_code=ExitCode.IO_CONFIG,
                reason_code=ReasonCode.IO_CONFIG_ERROR,
            )
        return unpack_skill_archive(data, root, archive_format=fmt, fs=app_ctx.fs)


__all__ = [
    "check_skill_result_in_dir",
    "pack_dir_or_spec",
    "parse_archive_format",
    "parse_skill_targets",
    "write_skill_result_to_dir",
]
