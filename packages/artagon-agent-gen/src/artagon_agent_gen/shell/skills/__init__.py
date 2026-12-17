"""Agent Skills shell adapters: confined validator, emitters, APM, archives, and compiler."""

from __future__ import annotations

from artagon_agent_gen.shell.skills._archive_checks import (
    DEFAULT_MAX_UNCOMPRESSED_BYTES,
    FORBIDDEN_ARCHIVE_DIRS,
    FORBIDDEN_ARCHIVE_FILENAMES,
    MAX_ARCHIVE_ENTRIES,
    ArchiveEntry,
    ArchiveFormat,
)
from artagon_agent_gen.shell.skills._common import (
    DEFAULT_SKILL_TARGETS,
    SKILL_TARGET_PREFIXES,
    CompiledSkillArtifact,
    SkillCompileResult,
)
from artagon_agent_gen.shell.skills.apm_emitter import (
    build_apm_exports_manifest,
    build_apm_lockfile_v4,
    compute_export_record,
    compute_framed_file_sha256,
    compute_framed_tree_sha256,
    emit_apm_exports,
    emit_apm_lockfile,
    emit_apm_manifest,
    render_apm_exports,
    render_apm_lockfile,
    render_apm_manifest,
)
from artagon_agent_gen.shell.skills.archive import (
    ArchivePackResult,
    ArchiveUnpackResult,
    pack_skill_archive,
    pack_skill_artifacts,
    pack_skill_dir,
    pack_skill_entries,
    unpack_skill_archive,
)
from artagon_agent_gen.shell.skills.compiler import (
    DRAFT_2020_12_URI,
    SkillSchemaScope,
    check_skill_bundle,
    compile_skill_bundle,
    export_skill_schema,
    render_skill_schema,
    write_skill_bundle,
)
from artagon_agent_gen.shell.skills.emitter import emit_skill_for_harness
from artagon_agent_gen.shell.skills.validator import validate_skill_dir, validate_skill_root

__all__ = [
    "DEFAULT_MAX_UNCOMPRESSED_BYTES",
    "DEFAULT_SKILL_TARGETS",
    "DRAFT_2020_12_URI",
    "FORBIDDEN_ARCHIVE_DIRS",
    "FORBIDDEN_ARCHIVE_FILENAMES",
    "MAX_ARCHIVE_ENTRIES",
    "SKILL_TARGET_PREFIXES",
    "ArchiveEntry",
    "ArchiveFormat",
    "ArchivePackResult",
    "ArchiveUnpackResult",
    "CompiledSkillArtifact",
    "SkillCompileResult",
    "SkillSchemaScope",
    "build_apm_exports_manifest",
    "build_apm_lockfile_v4",
    "check_skill_bundle",
    "compile_skill_bundle",
    "compute_export_record",
    "compute_framed_file_sha256",
    "compute_framed_tree_sha256",
    "emit_apm_exports",
    "emit_apm_lockfile",
    "emit_apm_manifest",
    "emit_skill_for_harness",
    "export_skill_schema",
    "pack_skill_archive",
    "pack_skill_artifacts",
    "pack_skill_dir",
    "pack_skill_entries",
    "render_apm_exports",
    "render_apm_lockfile",
    "render_apm_manifest",
    "render_skill_schema",
    "unpack_skill_archive",
    "validate_skill_dir",
    "validate_skill_root",
    "write_skill_bundle",
]
