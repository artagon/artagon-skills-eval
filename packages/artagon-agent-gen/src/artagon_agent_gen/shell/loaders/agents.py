"""Confined strict v2 AgentBundle loaders for YAML, JSON, TOML, Markdown, and Python DSL."""

from __future__ import annotations

import hashlib
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import cast

from pydantic import ValidationError

from artagon_agent_gen.domain.agents.spec import AgentBundle, AgentTemplate
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.primitives import (
    RawKebabSlug,
    RawSafeRelPath,
    RawSha256Hex,
    SafeRelPath,
    Sha256Hex,
)
from artagon_agent_gen.domain.validation_errors import validation_error_details
from artagon_agent_gen.ports.filesystem import ConfinedRoot, FilesystemPort
from artagon_agent_gen.shell.fs import DirFdFilesystemAdapter
from artagon_agent_gen.shell.loaders._yaml_strict import preflight_yaml
from artagon_agent_gen.shell.loaders.mcp import strict_json_loads, strict_yaml_loads
from artagon_agent_gen.shell.loaders.python_dsl import load_python_dsl, parse_python_spec_ref
from artagon_agent_gen.shims.parsing import FrontmatterSplitError, split_frontmatter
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
        raise _parse_error("Agent specification file is not valid UTF-8") from exc


def strict_toml_loads(raw: str) -> object:
    """Parse LF-only TOML using stdlib tomllib rejecting CR/CRLF and syntax errors."""
    if "\r" in raw:
        raise _parse_error("CR/CRLF line endings are forbidden in TOML input")
    try:
        return tomllib.loads(raw)
    except tomllib.TOMLDecodeError as exc:
        raise _parse_error("Invalid TOML syntax in agent specification") from exc


def _read_confined_bytes(path: Path, *, fs: FilesystemPort | None = None) -> bytes:
    adapter: FilesystemPort = DirFdFilesystemAdapter() if fs is None else fs
    try:
        rel_name = RawSafeRelPath(validate_safe_rel_path(path.name))
    except ValueError as exc:
        raise DomainError(
            "Invalid file name for confined agent specification",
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
            "Requested agent specification file does not exist",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.IO_CONFIG_ERROR,
        )
    return snap.content


def _validate_agent_or_bundle(payload: object) -> AgentBundle:
    if not isinstance(payload, Mapping):
        raise DomainError(
            "Agent specification root must be a mapping",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    raw_map = dict(cast("Mapping[object, object]", payload))
    if "agents" in raw_map or "schema_version" in raw_map:
        try:
            return AgentBundle.model_validate(raw_map)
        except ValidationError as exc:
            raise DomainError(
                "Invalid v2 agent bundle specification",
                exit_code=ExitCode.VALIDATION,
                reason_code=ReasonCode.VALIDATION_FAILED,
                details=validation_error_details(exc, AgentBundle),
            ) from exc
    try:
        spec = AgentTemplate.model_validate(raw_map)
    except ValidationError as exc:
        raise DomainError(
            "Invalid v2 agent template specification",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
            details=validation_error_details(exc, AgentTemplate),
        ) from exc
    return AgentBundle(name=RawKebabSlug(str(spec.slug)), agents=(spec,))


def _parse_markdown_template_text(raw_text: str) -> AgentBundle:
    try:
        fm_text, body_text = split_frontmatter(raw_text)
    except FrontmatterSplitError as exc:
        raise _parse_error("Invalid Markdown frontmatter in agent template") from exc
    preflight_yaml(fm_text, source="<agent-frontmatter>", line_offset=1)
    parsed_fm = strict_yaml_loads(fm_text)
    if not isinstance(parsed_fm, Mapping):
        raise _parse_error("Agent template frontmatter must be a YAML mapping")
    meta = dict(cast("Mapping[str, object]", parsed_fm))
    if "body" in meta:
        raise DomainError(
            "Frontmatter must not declare 'body' when Markdown body content is present",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    template_vars = meta.pop("template_vars", None)
    use_template = "{{" in body_text or "{%" in body_text or template_vars is not None
    if use_template:
        body_payload: dict[str, object] = {"kind": "template", "template": body_text}
        if template_vars is not None:
            body_payload["template_vars"] = template_vars
    else:
        body_payload = {"kind": "markdown", "markdown": body_text}
    merged: dict[str, object] = {**meta, "body": body_payload}
    return _validate_agent_or_bundle(merged)


def _parse_agent_text_by_suffix(text: str, suffix: str) -> AgentBundle:
    lower = suffix.lower()
    if lower in (".yaml", ".yml"):
        preflight_yaml(text, source="<agent-yaml>")
        return _validate_agent_or_bundle(strict_yaml_loads(text))
    if lower == ".json":
        return _validate_agent_or_bundle(strict_json_loads(text))
    if lower == ".toml":
        return _validate_agent_or_bundle(strict_toml_loads(text))
    if lower == ".md":
        return _parse_markdown_template_text(text)
    raise _parse_error(
        "Unsupported agent specification extension; expected .yaml, .yml, .json, .toml, .md, or .py"
    )


def load_agent_yaml(path: Path, *, fs: FilesystemPort | None = None) -> AgentBundle:
    """Load and validate a v2 AgentBundle or single AgentTemplate from YAML."""
    raw = _decode_utf8(_read_confined_bytes(path, fs=fs))
    preflight_yaml(raw, source=path.name)
    return _validate_agent_or_bundle(strict_yaml_loads(raw))


def load_agent_json(path: Path, *, fs: FilesystemPort | None = None) -> AgentBundle:
    """Load and validate a v2 AgentBundle or single AgentTemplate from strict JSON."""
    raw = _decode_utf8(_read_confined_bytes(path, fs=fs))
    return _validate_agent_or_bundle(strict_json_loads(raw))


def load_agent_toml(path: Path, *, fs: FilesystemPort | None = None) -> AgentBundle:
    """Load and validate a v2 AgentBundle or single AgentTemplate from TOML."""
    raw = _decode_utf8(_read_confined_bytes(path, fs=fs))
    return _validate_agent_or_bundle(strict_toml_loads(raw))


def load_agent_markdown(path: Path, *, fs: FilesystemPort | None = None) -> AgentBundle:
    """Load and validate a single-agent `.agent-template.md` from frontmatter + body."""
    raw = _decode_utf8(_read_confined_bytes(path, fs=fs))
    return _parse_markdown_template_text(raw)


def load_agent_bundle_from_root(
    root: ConfinedRoot,
    rel_path: SafeRelPath,
    fs: FilesystemPort,
) -> tuple[AgentBundle, Sha256Hex]:
    """Load a declarative v2 AgentBundle relative to an open ConfinedRoot with its SHA-256."""
    snap = fs.read_regular_snapshot(root, rel_path)
    if not snap.exists or snap.content is None:
        raise DomainError(
            "Requested agent specification file does not exist",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.IO_CONFIG_ERROR,
        )
    digest = snap.sha256 or RawSha256Hex(hashlib.sha256(snap.content).hexdigest())
    bundle = _parse_agent_text_by_suffix(_decode_utf8(snap.content), Path(str(rel_path)).suffix)
    return bundle, digest


def load_agent_bundle(
    source: str | Path,
    *,
    project_root: Path | None = None,
    trust_python_dsl: bool = False,
    fs: FilesystemPort | None = None,
) -> AgentBundle:
    """Auto-detect and load a v2 AgentBundle from YAML, JSON, TOML, Markdown, or Python DSL."""
    raw_ref = str(source)
    py_path, _ = parse_python_spec_ref(raw_ref)
    if py_path.suffix.lower() == ".py":
        effective_root = project_root if project_root is not None else py_path.parent
        return load_python_dsl(
            raw_ref,
            project_root=effective_root,
            trust_python_dsl=trust_python_dsl,
        )
    path = Path(raw_ref)
    raw_bytes = _read_confined_bytes(path, fs=fs)
    return _parse_agent_text_by_suffix(_decode_utf8(raw_bytes), path.suffix)


__all__ = [
    "load_agent_bundle",
    "load_agent_bundle_from_root",
    "load_agent_json",
    "load_agent_markdown",
    "load_agent_toml",
    "load_agent_yaml",
    "strict_toml_loads",
]
