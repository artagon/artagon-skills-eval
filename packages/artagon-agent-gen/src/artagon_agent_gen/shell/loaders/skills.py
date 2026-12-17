"""Confined YAML/JSON loaders for SkillBundle, SkillTemplate, and APM manifests/lockfiles."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from pathlib import Path
from typing import cast

from pydantic import BaseModel, ValidationError

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.primitives import (
    RawKebabSlug,
    RawSafeRelPath,
    RawSha256Hex,
    SafeRelPath,
    Sha256Hex,
)
from artagon_agent_gen.domain.skills.apm import ApmExportsManifest, ApmLockfile, ApmManifest
from artagon_agent_gen.domain.skills.names import to_portable_skill_name
from artagon_agent_gen.domain.skills.template import SkillBundle, SkillTemplate
from artagon_agent_gen.domain.validation_errors import validation_error_details
from artagon_agent_gen.ports.filesystem import ConfinedRoot, FilesystemPort
from artagon_agent_gen.shell.fs import DirFdFilesystemAdapter
from artagon_agent_gen.shell.loaders._yaml_strict import preflight_yaml
from artagon_agent_gen.shell.loaders.mcp import strict_json_loads, strict_yaml_loads
from artagon_agent_gen.shims.paths import validate_safe_rel_path


def _parse_error(message: str) -> DomainError:
    return DomainError(
        message,
        exit_code=ExitCode.VALIDATION,
        reason_code=ReasonCode.SCHEMA_PARSE_ERROR,
    )


def _decode_utf8(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _parse_error("Skill specification file is not valid UTF-8") from exc


def _read_confined_bytes(path: Path, *, fs: FilesystemPort | None = None) -> bytes:
    adapter: FilesystemPort = DirFdFilesystemAdapter() if fs is None else fs
    try:
        rel_name = RawSafeRelPath(validate_safe_rel_path(path.name))
    except ValueError as exc:
        raise DomainError(
            "Invalid file name for confined skill input",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
        ) from exc
    root = adapter.open_root(path.parent, writable=False)
    try:
        snap = adapter.read_regular_snapshot(root, rel_name)
    finally:
        adapter.close_root(root)
    if not snap.exists or snap.content is None:
        raise DomainError(
            "Requested skill input file does not exist",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.IO_CONFIG_ERROR,
        )
    return snap.content


def _parse_structured_text(text: str, suffix: str) -> object:
    lower = suffix.lower()
    if lower == ".json":
        return strict_json_loads(text)
    if lower in (".yaml", ".yml"):
        preflight_yaml(text, source="<skills-yaml>")
        return strict_yaml_loads(text)
    raise _parse_error("Unsupported skill file extension; expected .yaml, .yml, or .json")


def _freeze_parsed_sequences(value: object) -> object:
    """Recursively convert parsed YAML/JSON lists to tuples for strict FrozenModel validation."""
    if isinstance(value, list):
        seq = cast("list[object]", value)
        return tuple(_freeze_parsed_sequences(item) for item in seq)
    if isinstance(value, Mapping):
        raw_map = cast("Mapping[object, object]", value)
        return {k: _freeze_parsed_sequences(v) for k, v in raw_map.items()}
    return value


def _validate_model[ModelT: BaseModel](
    model_cls: type[ModelT],
    payload: object,
    *,
    error_message: str,
) -> ModelT:
    if not isinstance(payload, Mapping):
        raise DomainError(
            error_message,
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    raw_map = cast("Mapping[object, object]", payload)
    frozen = cast("dict[object, object]", _freeze_parsed_sequences(raw_map))
    try:
        return model_cls.model_validate(frozen)
    except ValidationError as exc:
        raise DomainError(
            error_message,
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
            details=validation_error_details(exc, model_cls),
        ) from exc


def _validate_skill_or_bundle(payload: object) -> SkillBundle:
    if not isinstance(payload, Mapping):
        raise DomainError(
            "Skill bundle specification root must be a mapping",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    raw_map = dict(cast("Mapping[object, object]", payload))
    if "skills" in raw_map or "schema_version" in raw_map:
        return _validate_model(
            SkillBundle,
            raw_map,
            error_message="Invalid v1 skill bundle specification",
        )
    template = _validate_model(
        SkillTemplate,
        raw_map,
        error_message="Invalid v1 skill template specification",
    )
    try:
        bundle_slug = RawKebabSlug(str(to_portable_skill_name(template.frontmatter.name)))
    except ValueError as exc:
        raise DomainError(
            "Single-skill wrapper requires a portable ASCII kebab-case skill name",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        ) from exc
    return SkillBundle(name=bundle_slug, skills=(template,))


def load_skill_template(path: Path, *, fs: FilesystemPort | None = None) -> SkillTemplate:
    """Load and validate a single SkillTemplate from YAML or JSON via FilesystemPort."""
    text = _decode_utf8(_read_confined_bytes(path, fs=fs))
    parsed = _parse_structured_text(text, path.suffix)
    return _validate_model(
        SkillTemplate,
        parsed,
        error_message="Invalid v1 skill template specification",
    )


def load_skill_bundle(path: Path, *, fs: FilesystemPort | None = None) -> SkillBundle:
    """Load and validate a SkillBundle (or single SkillTemplate) from YAML or JSON."""
    text = _decode_utf8(_read_confined_bytes(path, fs=fs))
    parsed = _parse_structured_text(text, path.suffix)
    return _validate_skill_or_bundle(parsed)


def load_skill_bundle_from_root(
    root: ConfinedRoot,
    rel_path: SafeRelPath,
    fs: FilesystemPort,
) -> tuple[SkillBundle, Sha256Hex]:
    """Load a SkillBundle relative to an already-open ConfinedRoot returning its SHA-256."""
    snap = fs.read_regular_snapshot(root, rel_path)
    if not snap.exists or snap.content is None:
        raise DomainError(
            "Requested skill specification file does not exist",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.IO_CONFIG_ERROR,
        )
    digest = snap.sha256 or RawSha256Hex(hashlib.sha256(snap.content).hexdigest())
    parsed = _parse_structured_text(_decode_utf8(snap.content), Path(str(rel_path)).suffix)
    return _validate_skill_or_bundle(parsed), digest


def load_apm_manifest(path: Path, *, fs: FilesystemPort | None = None) -> ApmManifest:
    """Load and validate an APM package manifest (apm.yml) via FilesystemPort."""
    text = _decode_utf8(_read_confined_bytes(path, fs=fs))
    parsed = _parse_structured_text(text, path.suffix)
    return _validate_model(
        ApmManifest,
        parsed,
        error_message="Invalid APM manifest specification",
    )


def load_apm_lockfile(path: Path, *, fs: FilesystemPort | None = None) -> ApmLockfile:
    """Load and validate a versioned APM lockfile (apm.lock.yaml) via FilesystemPort."""
    text = _decode_utf8(_read_confined_bytes(path, fs=fs))
    parsed = _parse_structured_text(text, path.suffix)
    return _validate_model(
        ApmLockfile,
        parsed,
        error_message="Invalid APM lockfile specification",
    )


def load_apm_exports(path: Path, *, fs: FilesystemPort | None = None) -> ApmExportsManifest:
    """Load and validate an APM exports integrity inventory (apm.exports.json)."""
    text = _decode_utf8(_read_confined_bytes(path, fs=fs))
    parsed = _parse_structured_text(text, path.suffix)
    return _validate_model(
        ApmExportsManifest,
        parsed,
        error_message="Invalid APM exports manifest specification",
    )


__all__ = [
    "load_apm_exports",
    "load_apm_lockfile",
    "load_apm_manifest",
    "load_skill_bundle",
    "load_skill_bundle_from_root",
    "load_skill_template",
]
