"""Confined dir_fd on-disk Agent Skill validator with frontmatter-resilient security scans."""

from __future__ import annotations

import base64
import datetime
import math
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import cast

from artagon_agent_gen.domain.collections import JsonValue, pmap_from
from artagon_agent_gen.domain.errors import DomainError
from artagon_agent_gen.domain.lint._skill_fallback import build_resilient_failure_report
from artagon_agent_gen.domain.primitives import RawSafeRelPath, SafeRelPath
from artagon_agent_gen.domain.skills.diagnostics import (
    DiagnosticSeverity,
    SkillComplianceProfile,
    SkillDiagnostic,
    SkillValidationReport,
)
from artagon_agent_gen.domain.skills.frontmatter import ParsedSkillFrontmatter
from artagon_agent_gen.domain.skills.scanner import evaluate_skill_compliance, scan_skill_content
from artagon_agent_gen.domain.skills.template import SkillResourceCategory, SkillResourceFile
from artagon_agent_gen.ports.filesystem import ConfinedRoot, FilesystemPort
from artagon_agent_gen.shell.fs import DirFdFilesystemAdapter
from artagon_agent_gen.shell.loaders._yaml_strict import preflight_yaml
from artagon_agent_gen.shell.loaders.mcp import strict_yaml_loads
from artagon_agent_gen.shims.parsing import FrontmatterSplitError, split_frontmatter


def _freeze_yaml_value(value: object) -> JsonValue:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, (datetime.date, datetime.datetime)):
        return value.isoformat()
    if isinstance(value, (list, tuple)):
        seq = cast("list[object] | tuple[object, ...]", value)
        return tuple(_freeze_yaml_value(item) for item in seq)
    if isinstance(value, Mapping):
        raw_map = cast("Mapping[object, object]", value)
        return pmap_from({str(k): _freeze_yaml_value(v) for k, v in raw_map.items()})
    return str(value)


def _infer_resource_category(rel_path: str) -> SkillResourceCategory:
    if rel_path.startswith("scripts/"):
        return "script"
    if rel_path.startswith("assets/"):
        return "asset"
    return "reference"


def _lowercase_skill_warn(path: str) -> tuple[SkillDiagnostic, ...]:
    return (
        SkillDiagnostic(
            severity=DiagnosticSeverity.WARNING,
            code="skill_md_lowercase",
            path=path,
            message="Skill file should be named 'SKILL.md' (uppercase) for portable hosts",
        ),
    )


def _find_skill_entry(
    root: ConfinedRoot,
    all_files: tuple[SafeRelPath, ...],
    fs: FilesystemPort,
) -> tuple[SafeRelPath | None, tuple[SkillDiagnostic, ...]]:
    top_level = [rel for rel in all_files if "/" not in str(rel)]
    for rel in top_level:
        if str(rel) == "SKILL.md":
            return rel, ()
    for rel in top_level:
        if str(rel).casefold() == "skill.md":
            return rel, _lowercase_skill_warn(str(rel))
    for candidate in ("SKILL.md", "skill.md"):
        snap = fs.read_regular_snapshot(root, RawSafeRelPath(candidate))
        if snap.exists:
            return snap.rel_path, (
                () if candidate == "SKILL.md" else _lowercase_skill_warn(candidate)
            )
    return None, ()


def _build_resource_file(rel: SafeRelPath, raw: bytes, executable: bool) -> SkillResourceFile:
    category = _infer_resource_category(str(rel))
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return SkillResourceFile(
            rel_path=rel,
            category=category,
            bytes_b64=base64.b64encode(raw).decode("ascii"),
            executable=executable,
        )
    return SkillResourceFile(rel_path=rel, category=category, content=text, executable=executable)


def _nested_skill_diag(rel_str: str, severity: DiagnosticSeverity) -> SkillDiagnostic | None:
    leaf = PurePosixPath(rel_str).name
    if leaf == "SKILL.md" or leaf.casefold() != "skill.md":
        return None
    return SkillDiagnostic(
        severity=severity,
        code="nested_skill_md",
        path=rel_str,
        message="Nested skill.md rejected by upload surfaces; rename the nested file",
    )


def _load_resources(
    root: ConfinedRoot,
    all_files: tuple[SafeRelPath, ...],
    entry_path: SafeRelPath | None,
    profile: SkillComplianceProfile,
    fs: FilesystemPort,
) -> tuple[tuple[SkillResourceFile, ...], list[SkillDiagnostic]]:
    resources: list[SkillResourceFile] = []
    extra_diags: list[SkillDiagnostic] = []
    entry_folded = str(entry_path).casefold() if entry_path is not None else None
    nested_sev = (
        DiagnosticSeverity.ERROR
        if profile is SkillComplianceProfile.UPLOAD
        else DiagnosticSeverity.WARNING
    )
    for rel in all_files:
        rel_str = str(rel)
        if entry_folded is not None and "/" not in rel_str and rel_str.casefold() == entry_folded:
            continue
        snap = fs.read_regular_snapshot(root, rel)
        raw = snap.content if snap.content is not None else b""
        executable = bool(snap.mode is not None and (snap.mode & 0o111) != 0)
        resources.append(_build_resource_file(rel, raw, executable))
        nested = _nested_skill_diag(rel_str, nested_sev)
        if nested is not None:
            extra_diags.append(nested)
    return tuple(resources), extra_diags


def _int_detail(exc: DomainError, key: str) -> int | None:
    value = exc.details.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _parse_skill_frontmatter(
    raw_bytes: bytes,
    entry_str: str,
) -> tuple[ParsedSkillFrontmatter, str, str] | SkillDiagnostic:
    try:
        raw_text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return SkillDiagnostic(
            severity=DiagnosticSeverity.ERROR,
            code="skill_md_invalid_utf8",
            path=entry_str,
            message="SKILL.md must be valid UTF-8",
        )
    try:
        fm_text, body_text = split_frontmatter(raw_text)
    except FrontmatterSplitError as exc:
        return SkillDiagnostic(
            severity=DiagnosticSeverity.ERROR,
            code="frontmatter_invalid",
            path=entry_str,
            message=str(exc),
        )
    try:
        preflight_yaml(fm_text, source=entry_str, line_offset=1)
        raw_fm = strict_yaml_loads(fm_text)
    except DomainError as exc:
        return SkillDiagnostic(
            severity=DiagnosticSeverity.ERROR,
            code="frontmatter_yaml_invalid",
            path=entry_str,
            message=str(exc),
            line=_int_detail(exc, "line"),
            column=_int_detail(exc, "column"),
        )
    if not isinstance(raw_fm, Mapping):
        return SkillDiagnostic(
            severity=DiagnosticSeverity.ERROR,
            code="frontmatter_not_mapping",
            path=entry_str,
            message="SKILL.md YAML frontmatter must be a mapping",
        )
    fm_map = cast("Mapping[object, object]", raw_fm)
    frozen: dict[str, JsonValue] = {str(k): _freeze_yaml_value(v) for k, v in fm_map.items()}
    return ParsedSkillFrontmatter.from_mapping(frozen), fm_text, body_text


def _merge_unique_diagnostics(
    primary: Sequence[SkillDiagnostic],
    extra: Sequence[SkillDiagnostic],
) -> tuple[SkillDiagnostic, ...]:
    seen: set[tuple[str, str, int | None, int | None, str]] = set()
    merged: list[SkillDiagnostic] = []
    for item in (*primary, *extra):
        key = (item.code, item.path, item.line, item.column, item.message)
        if key not in seen:
            seen.add(key)
            merged.append(item)
    return tuple(merged)


def validate_skill_root(
    root: ConfinedRoot,
    *,
    dir_name: str,
    profile: SkillComplianceProfile = SkillComplianceProfile.PORTABLE,
    fs: FilesystemPort,
) -> SkillValidationReport:
    """Validate an already-opened confined skill root directory against compliance rules."""
    all_files = fs.list_regular_files(root)
    entry_path, entry_warns = _find_skill_entry(root, all_files, fs)
    resources, res_warns = _load_resources(root, all_files, entry_path, profile, fs)
    combined_extra = (*entry_warns, *res_warns)
    if entry_path is None:
        return build_resilient_failure_report(
            profile=profile,
            parse_error=SkillDiagnostic(
                severity=DiagnosticSeverity.ERROR,
                code="skill_md_missing",
                path="SKILL.md",
                message="SKILL.md not found in skill directory",
            ),
            raw_bytes=None,
            entry_str="SKILL.md",
            resources=resources,
            extra_diags=combined_extra,
        )
    snap = fs.read_regular_snapshot(root, entry_path)
    raw_bytes = snap.content if snap.content is not None else b""
    entry_str = str(entry_path)
    parsed_or_err = _parse_skill_frontmatter(raw_bytes, entry_str)
    if isinstance(parsed_or_err, SkillDiagnostic):
        return build_resilient_failure_report(
            profile=profile,
            parse_error=parsed_or_err,
            raw_bytes=raw_bytes,
            entry_str=entry_str,
            resources=resources,
            extra_diags=combined_extra,
        )
    parsed, fm_text, body_text = parsed_or_err
    report = evaluate_skill_compliance(parsed, body_text, dir_name, resources, profile)
    raw_fm_diags = scan_skill_content(fm_text, path=entry_str)
    all_diags = _merge_unique_diagnostics((*combined_extra, *report.diagnostics), raw_fm_diags)
    return report.evolve(diagnostics=all_diags)


def validate_skill_dir(
    root_path: Path,
    *,
    profile: SkillComplianceProfile = SkillComplianceProfile.PORTABLE,
    fs: FilesystemPort | None = None,
) -> SkillValidationReport:
    """Validate an on-disk Agent Skill directory via dir_fd-confined FilesystemPort."""
    adapter: FilesystemPort = DirFdFilesystemAdapter() if fs is None else fs
    root = adapter.open_root(root_path, writable=False)
    try:
        return validate_skill_root(root, dir_name=root_path.name, profile=profile, fs=adapter)
    finally:
        adapter.close_root(root)


__all__ = [
    "validate_skill_dir",
    "validate_skill_root",
]
