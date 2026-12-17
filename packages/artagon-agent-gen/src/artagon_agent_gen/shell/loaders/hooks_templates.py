"""Confined strict YAML/JSON loaders for HookBundle, CommandBundle, RuleBundle, and PluginBundle."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from pathlib import Path
from typing import cast

from pydantic import BaseModel, ValidationError

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.hooks.models import HookBundle
from artagon_agent_gen.domain.primitives import (
    RawSafeRelPath,
    RawSha256Hex,
    SafeRelPath,
    Sha256Hex,
)
from artagon_agent_gen.domain.templates.bundle import PluginBundle
from artagon_agent_gen.domain.templates.commands import CommandBundle
from artagon_agent_gen.domain.templates.rules import RuleBundle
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
        raise _parse_error("Specification file is not valid UTF-8") from exc


def _parse_by_suffix(text: str, suffix: str) -> object:
    lower = suffix.lower()
    if lower == ".json":
        return strict_json_loads(text)
    if lower in (".yaml", ".yml"):
        preflight_yaml(text, source="<hooks-templates-yaml>")
        return strict_yaml_loads(text)
    raise _parse_error("Unsupported specification extension; expected .json, .yaml, or .yml")


def _read_confined_bytes_and_sha(
    path: Path,
    *,
    fs: FilesystemPort | None = None,
) -> tuple[bytes, Sha256Hex]:
    adapter: FilesystemPort = DirFdFilesystemAdapter() if fs is None else fs
    try:
        rel_name = RawSafeRelPath(validate_safe_rel_path(path.name))
    except ValueError as exc:
        raise DomainError(
            "Invalid file name for confined specification input",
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
            "Requested specification file does not exist",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.IO_CONFIG_ERROR,
        )
    digest = snap.sha256 or RawSha256Hex(hashlib.sha256(snap.content).hexdigest())
    return snap.content, digest


def _read_root_bytes_and_sha(
    root: ConfinedRoot,
    rel_path: SafeRelPath,
    fs: FilesystemPort,
) -> tuple[bytes, Sha256Hex]:
    snap = fs.read_regular_snapshot(root, rel_path)
    if not snap.exists or snap.content is None:
        raise DomainError(
            "Requested specification file does not exist",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.IO_CONFIG_ERROR,
        )
    digest = snap.sha256 or RawSha256Hex(hashlib.sha256(snap.content).hexdigest())
    return snap.content, digest


def _validate_spec_model[ModelT: BaseModel](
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
    try:
        return model_cls.model_validate(dict(raw_map))
    except ValidationError as exc:
        raise DomainError(
            error_message,
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
            details=validation_error_details(exc, model_cls),
        ) from exc


def _load_model_with_sha[ModelT: BaseModel](
    path: Path,
    model_cls: type[ModelT],
    *,
    error_message: str,
    fs: FilesystemPort | None = None,
) -> tuple[ModelT, Sha256Hex]:
    raw_bytes, digest = _read_confined_bytes_and_sha(path, fs=fs)
    parsed = _parse_by_suffix(_decode_utf8(raw_bytes), path.suffix)
    return _validate_spec_model(model_cls, parsed, error_message=error_message), digest


def _load_model_from_root[ModelT: BaseModel](
    root: ConfinedRoot,
    rel_path: SafeRelPath,
    fs: FilesystemPort,
    model_cls: type[ModelT],
    *,
    error_message: str,
) -> tuple[ModelT, Sha256Hex]:
    raw_bytes, digest = _read_root_bytes_and_sha(root, rel_path, fs)
    parsed = _parse_by_suffix(_decode_utf8(raw_bytes), Path(str(rel_path)).suffix)
    return _validate_spec_model(model_cls, parsed, error_message=error_message), digest


def load_hook_bundle_with_sha256(
    path: Path,
    *,
    fs: FilesystemPort | None = None,
) -> tuple[HookBundle, Sha256Hex]:
    """Load a confined YAML/JSON HookBundle along with its raw SHA-256 digest."""
    return _load_model_with_sha(
        path,
        HookBundle,
        error_message="Invalid hook bundle specification",
        fs=fs,
    )


def load_hook_bundle(path: Path, *, fs: FilesystemPort | None = None) -> HookBundle:
    """Load and validate a confined YAML/JSON HookBundle with redacted error projection."""
    bundle, _ = load_hook_bundle_with_sha256(path, fs=fs)
    return bundle


def load_hook_bundle_from_root(
    root: ConfinedRoot,
    rel_path: SafeRelPath,
    fs: FilesystemPort,
) -> tuple[HookBundle, Sha256Hex]:
    """Load a HookBundle relative to an open ConfinedRoot with its raw SHA-256 digest."""
    return _load_model_from_root(
        root,
        rel_path,
        fs,
        HookBundle,
        error_message="Invalid hook bundle specification",
    )


def load_command_bundle(path: Path, *, fs: FilesystemPort | None = None) -> CommandBundle:
    """Load and validate a confined YAML/JSON CommandBundle with redacted error projection."""
    bundle, _ = _load_model_with_sha(
        path,
        CommandBundle,
        error_message="Invalid command bundle specification",
        fs=fs,
    )
    return bundle


def load_command_bundle_from_root(
    root: ConfinedRoot,
    rel_path: SafeRelPath,
    fs: FilesystemPort,
) -> tuple[CommandBundle, Sha256Hex]:
    """Load a CommandBundle relative to an open ConfinedRoot with its raw SHA-256 digest."""
    return _load_model_from_root(
        root,
        rel_path,
        fs,
        CommandBundle,
        error_message="Invalid command bundle specification",
    )


def load_rule_bundle(path: Path, *, fs: FilesystemPort | None = None) -> RuleBundle:
    """Load and validate a confined YAML/JSON RuleBundle with redacted error projection."""
    bundle, _ = _load_model_with_sha(
        path,
        RuleBundle,
        error_message="Invalid rule bundle specification",
        fs=fs,
    )
    return bundle


def load_rule_bundle_from_root(
    root: ConfinedRoot,
    rel_path: SafeRelPath,
    fs: FilesystemPort,
) -> tuple[RuleBundle, Sha256Hex]:
    """Load a RuleBundle relative to an open ConfinedRoot with its raw SHA-256 digest."""
    return _load_model_from_root(
        root,
        rel_path,
        fs,
        RuleBundle,
        error_message="Invalid rule bundle specification",
    )


def load_plugin_bundle_with_sha256(
    path: Path,
    *,
    fs: FilesystemPort | None = None,
) -> tuple[PluginBundle, Sha256Hex]:
    """Load a confined YAML/JSON PluginBundle along with its raw SHA-256 digest."""
    return _load_model_with_sha(
        path,
        PluginBundle,
        error_message="Invalid plugin bundle specification",
        fs=fs,
    )


def load_plugin_bundle(path: Path, *, fs: FilesystemPort | None = None) -> PluginBundle:
    """Load and validate a confined YAML/JSON PluginBundle with redacted error projection."""
    bundle, _ = load_plugin_bundle_with_sha256(path, fs=fs)
    return bundle


def load_plugin_bundle_from_root(
    root: ConfinedRoot,
    rel_path: SafeRelPath,
    fs: FilesystemPort,
) -> tuple[PluginBundle, Sha256Hex]:
    """Load a PluginBundle relative to an open ConfinedRoot with its raw SHA-256 digest."""
    return _load_model_from_root(
        root,
        rel_path,
        fs,
        PluginBundle,
        error_message="Invalid plugin bundle specification",
    )


__all__ = [
    "load_command_bundle",
    "load_command_bundle_from_root",
    "load_hook_bundle",
    "load_hook_bundle_from_root",
    "load_hook_bundle_with_sha256",
    "load_plugin_bundle",
    "load_plugin_bundle_from_root",
    "load_plugin_bundle_with_sha256",
    "load_rule_bundle",
    "load_rule_bundle_from_root",
]
