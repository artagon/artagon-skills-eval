"""Deterministic SkillBundle compiler, confined write/drift checks, and Draft 2020-12 schema."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from enum import StrEnum
from typing import Final, assert_never

from pydantic import TypeAdapter

from artagon_agent_gen.domain.config.drift import (
    DriftEntry,
    DriftKind,
    DriftReport,
    build_modified_drift_entry,
)
from artagon_agent_gen.domain.config.scope import ConfigScope, ProjectScope
from artagon_agent_gen.domain.errors import DomainError, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.hooks.models import OperatorTrustContext
from artagon_agent_gen.domain.primitives import RawSha256Hex, SafeRelPath, Sha256Hex
from artagon_agent_gen.domain.skills.apm import ApmExportsManifest, ApmLockfile, ApmManifest
from artagon_agent_gen.domain.skills.template import SkillBundle, SkillTemplate
from artagon_agent_gen.ports.filesystem import (
    ConfinedRoot,
    FilesystemPort,
    WriteEntry,
    WriteReport,
)
from artagon_agent_gen.ports.templates import TemplatePort
from artagon_agent_gen.shell.fs import assert_no_path_collisions
from artagon_agent_gen.shell.jinja import StrictJinjaTemplateAdapter
from artagon_agent_gen.shell.skills._common import (
    DEFAULT_SKILL_TARGETS,
    CompiledSkillArtifact,
    SkillCompileResult,
    check_skill_artifact_collisions,
)
from artagon_agent_gen.shell.skills.emitter import emit_skill_for_harness

DRAFT_2020_12_URI: Final[str] = "https://json-schema.org/draft/2020-12/schema"


class SkillSchemaScope(StrEnum):
    """Typed Draft 2020-12 JSON Schema scopes for skill and APM models."""

    BUNDLE = "bundle"
    TEMPLATE = "template"
    APM_MANIFEST = "apm-manifest"
    APM_LOCK = "apm-lock"
    APM_EXPORTS = "apm-exports"


def _resolve_skill_targets(
    template: SkillTemplate,
    explicit_targets: tuple[HarnessId, ...] | None,
) -> tuple[HarnessId, ...]:
    if template.targets:
        if explicit_targets is None:
            return template.targets
        allowed = set(explicit_targets)
        return tuple(target for target in template.targets if target in allowed)
    return DEFAULT_SKILL_TARGETS if explicit_targets is None else explicit_targets


def compile_skill_bundle(
    bundle: SkillBundle,
    *,
    targets: Iterable[HarnessId] | None = None,
    scope: ConfigScope | None = None,
    templates: TemplatePort | None = None,
    trust: OperatorTrustContext | None = None,
    bundle_sha256: Sha256Hex | None = None,
) -> SkillCompileResult:
    """Purely compile a SkillBundle across selected harnesses with APFS/NFC collision checks."""
    eff_scope: ConfigScope = ProjectScope(kind="project") if scope is None else scope
    eff_templates: TemplatePort = StrictJinjaTemplateAdapter() if templates is None else templates
    eff_trust = OperatorTrustContext() if trust is None else trust
    explicit = tuple(dict.fromkeys(targets)) if targets is not None else None

    artifacts: list[CompiledSkillArtifact] = []
    warnings: list[str] = []
    for template in bundle.skills:
        skill_name = str(template.frontmatter.name)
        for harness in _resolve_skill_targets(template, explicit):
            out = emit_skill_for_harness(
                template,
                harness=harness,
                scope=eff_scope,
                templates=eff_templates,
                trust=eff_trust,
                bundle_name=bundle.name,
                bundle_sha256=bundle_sha256,
            )
            artifacts.extend(out.artifacts)
            for warn in out.warnings:
                tagged = f"{harness.value}/{skill_name}: {warn}"
                if tagged not in warnings:
                    warnings.append(tagged)
    check_skill_artifact_collisions(artifacts)
    ordered = tuple(sorted(artifacts, key=lambda item: str(item.rel_path)))
    return SkillCompileResult(artifacts=ordered, warnings=tuple(warnings))


def write_skill_bundle(
    result: SkillCompileResult,
    root: ConfinedRoot,
    fs: FilesystemPort,
) -> WriteReport:
    """Atomically write compiled skill artifacts via FilesystemPort CAS with collision checks."""
    assert_no_path_collisions([(root.root_id, art.rel_path) for art in result.artifacts])
    written: list[SafeRelPath] = []
    unchanged: list[SafeRelPath] = []
    for art in result.artifacts:
        try:
            current = fs.read_regular_snapshot(root, art.rel_path)
            if current.exists and current.content == art.content and current.mode == art.mode:
                unchanged.append(art.rel_path)
                continue
            _ = fs.write_atomic_cas(
                root,
                WriteEntry(
                    rel_path=art.rel_path,
                    payload=art.content,
                    mode=art.mode,
                    expected_snapshot=current,
                ),
            )
            written.append(art.rel_path)
        except DomainError as exc:
            return WriteReport(
                written=tuple(written),
                unchanged=tuple(unchanged),
                failed_at=art.rel_path,
                error=exc,
            )
    return WriteReport(written=tuple(written), unchanged=tuple(unchanged))


def _classify_modified_entry(
    art: CompiledSkillArtifact,
    *,
    existing_bytes: bytes,
    actual_sha: Sha256Hex,
    actual_mode: int | None,
) -> DriftEntry:
    try:
        expected_text = art.content.decode("utf-8")
    except UnicodeDecodeError:
        return DriftEntry(
            rel_path=art.rel_path,
            kind=DriftKind.MODIFIED,
            is_secret_bearing=art.is_secret_bearing,
            expected_sha256=art.sha256,
            actual_sha256=actual_sha,
            expected_mode=art.mode,
            actual_mode=actual_mode,
            diff=None,
        )
    try:
        existing_text = existing_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return DriftEntry(
            rel_path=art.rel_path,
            kind=DriftKind.MALFORMED_EXISTING,
            is_secret_bearing=art.is_secret_bearing,
            expected_sha256=art.sha256,
            actual_sha256=actual_sha,
            expected_mode=art.mode,
            actual_mode=actual_mode,
            diff=None,
        )
    return build_modified_drift_entry(
        rel_path=art.rel_path,
        existing_text=existing_text,
        expected_text=expected_text,
        actual_sha256=actual_sha,
        expected_sha256=art.sha256,
        is_secret_bearing=art.is_secret_bearing,
    )


def _classify_skill_drift(
    art: CompiledSkillArtifact,
    root: ConfinedRoot,
    fs: FilesystemPort,
) -> DriftEntry | None:
    try:
        snap = fs.read_regular_snapshot(root, art.rel_path)
    except DomainError as exc:
        if exc.reason_code is ReasonCode.SYMLINK_REJECTED:
            return DriftEntry(
                rel_path=art.rel_path,
                kind=DriftKind.SYMLINK_REJECTED,
                is_secret_bearing=art.is_secret_bearing,
                expected_sha256=art.sha256,
                expected_mode=art.mode,
            )
        raise
    if not snap.exists or snap.content is None:
        return DriftEntry(
            rel_path=art.rel_path,
            kind=DriftKind.MISSING,
            is_secret_bearing=art.is_secret_bearing,
            expected_sha256=art.sha256,
            expected_mode=art.mode,
        )
    actual_sha = snap.sha256 or RawSha256Hex(hashlib.sha256(snap.content).hexdigest())
    if snap.content != art.content:
        return _classify_modified_entry(
            art,
            existing_bytes=snap.content,
            actual_sha=actual_sha,
            actual_mode=snap.mode,
        )
    if snap.mode is not None and snap.mode != art.mode:
        return DriftEntry(
            rel_path=art.rel_path,
            kind=DriftKind.MODE_CHANGED,
            is_secret_bearing=art.is_secret_bearing,
            expected_sha256=art.sha256,
            actual_sha256=actual_sha,
            expected_mode=art.mode,
            actual_mode=snap.mode,
        )
    return None


def check_skill_bundle(
    result: SkillCompileResult,
    root: ConfinedRoot,
    fs: FilesystemPort,
) -> DriftReport:
    """Strictly read-only drift verification for compiled skill artifacts via FilesystemPort."""
    entries: list[DriftEntry] = []
    for art in result.artifacts:
        drift = _classify_skill_drift(art, root, fs)
        if drift is not None:
            entries.append(drift)
    ordered = tuple(sorted(entries, key=lambda item: (str(item.rel_path), item.kind.value)))
    return DriftReport(entries=ordered)


def export_skill_schema(scope: SkillSchemaScope = SkillSchemaScope.BUNDLE) -> dict[str, object]:
    """Export deterministic Draft 2020-12 JSON Schema for skill or APM models."""
    match scope:
        case SkillSchemaScope.BUNDLE:
            schema = TypeAdapter(SkillBundle).json_schema(mode="validation", by_alias=True)
            title = "ArtagonSkillBundleV1"
        case SkillSchemaScope.TEMPLATE:
            schema = TypeAdapter(SkillTemplate).json_schema(mode="validation", by_alias=True)
            title = "ArtagonSkillTemplateV1"
        case SkillSchemaScope.APM_MANIFEST:
            schema = TypeAdapter(ApmManifest).json_schema(mode="validation", by_alias=True)
            title = "ArtagonApmManifestV1"
        case SkillSchemaScope.APM_LOCK:
            schema = TypeAdapter(ApmLockfile).json_schema(mode="validation", by_alias=True)
            title = "ArtagonApmLockfileV4"
        case SkillSchemaScope.APM_EXPORTS:
            schema = TypeAdapter(ApmExportsManifest).json_schema(mode="validation", by_alias=True)
            title = "ArtagonApmExportsManifestV1"
        case _:
            assert_never(scope)
    return {
        "$schema": DRAFT_2020_12_URI,
        "title": title,
        **schema,
    }


def render_skill_schema(scope: SkillSchemaScope = SkillSchemaScope.BUNDLE) -> str:
    """Serialize deterministic LF-only Draft 2020-12 JSON Schema text for skills."""
    return json.dumps(export_skill_schema(scope), indent=2, sort_keys=True) + "\n"


__all__ = [
    "DRAFT_2020_12_URI",
    "SkillSchemaScope",
    "check_skill_bundle",
    "compile_skill_bundle",
    "export_skill_schema",
    "render_skill_schema",
    "write_skill_bundle",
]
