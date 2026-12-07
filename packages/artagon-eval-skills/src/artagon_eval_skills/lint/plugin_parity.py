"""Tier-2 multi-client plugin manifest parity; re-exports the `evals/` suite hygiene check."""

from __future__ import annotations

import os
import posixpath
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from expression import Error, Ok

from artagon_eval_core.domain.primitives import RedactedStr, static_redacted_literal
from artagon_eval_core.ports.effects import SecretScrubberPort
from artagon_eval_core.shell.custody_fs import PosixFilesystemPort
from artagon_eval_skills.lint.eval_parity import KIMI_RE, check_eval_suites as check_eval_suites
from artagon_eval_skills.lint.models import LintFinding, LintSeverity, make_finding
from artagon_eval_skills.lint.portability import is_relative_only, local_path_hits
from artagon_eval_skills.lint.scan import (
    is_mapping,
    is_sequence,
    parse_structured,
    rel_posix,
)
from artagon_eval_skills.lint.security import secret_hit_lines

type _Doc = Mapping[object, object]
type _Declared = tuple[tuple[str, object], ...]

MANIFEST_FILES: Final[tuple[str, ...]] = (
    ".claude-plugin/plugin.json",
    ".codex-plugin/plugin.json",
    ".copilot-plugin/plugin.json",
    "plugin.json",
    "apm.yml",
)
_PATH_KEYS: Final[tuple[str, ...]] = (
    "skills",
    "commands",
    "agents",
    "hooks",
    "includes",
    "outputStyles",
)

_M_UNREADABLE: Final = static_redacted_literal("Manifest is not a readable regular UTF-8 file")
_M_INVALID: Final = static_redacted_literal("Manifest is not a well-formed JSON or YAML mapping")
_M_HIT: Final = static_redacted_literal("Secret or PII detected in manifest; value withheld")
_M_KIMI: Final = static_redacted_literal("Manifest references the removed kimi harness")
_M_NO_NAME: Final = static_redacted_literal("Manifest lacks a non-empty string name")
_M_NO_VERSION: Final = static_redacted_literal("Manifest lacks a string version")
_M_PATH: Final = static_redacted_literal(
    "Manifest path must be relative and stay inside the plugin"
)
_M_NO_SKILLS: Final = static_redacted_literal("Manifest skills path is not an existing directory")
_M_NAME: Final = static_redacted_literal("Manifest name differs from the first manifest")
_M_VERSION: Final = static_redacted_literal("Manifest version differs from the first manifest")
_M_SKILLS: Final = static_redacted_literal("Manifest skills path differs from the first manifest")


@dataclass(frozen=True, slots=True)
class ManifestFacts:
    """Parity-relevant fields of one parsed manifest; None means the field is not declared."""

    rel: str
    name: str | None
    version: str | None
    skills: frozenset[str] | None


@dataclass(frozen=True, slots=True)
class _PluginScan:
    plugin_dir: Path
    root: Path
    scrubber: SecretScrubberPort

    def finding(
        self,
        severity: LintSeverity,
        rule_id: str,
        message: RedactedStr,
        rel: str,
        line: int | None = None,
    ) -> LintFinding:
        return make_finding(
            tier="tier2",
            severity=severity,
            rule_id=rule_id,
            message=message,
            rel_path=rel_posix(self.root, self.plugin_dir / rel),
            line=line,
        )


def _declared_paths(doc: _Doc, key: str) -> tuple[str, ...]:
    value = doc.get(key)
    if isinstance(value, str):
        return (value,)
    if is_sequence(value):
        return tuple(item for item in value if isinstance(item, str))
    return ()


def _non_empty_str(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def manifest_facts(rel: str, doc: _Doc) -> ManifestFacts:
    """Extract name, version, and normalized skills paths from one manifest mapping."""
    skills = frozenset(posixpath.normpath(path) for path in _declared_paths(doc, "skills"))
    return ManifestFacts(
        rel=rel,
        name=_non_empty_str(doc.get("name")),
        version=_non_empty_str(doc.get("version")),
        skills=skills if "skills" in doc else None,
    )


def _text_findings(scan: _PluginScan, rel: str, text: str) -> Iterator[LintFinding]:
    for line_no in secret_hit_lines(text, scan.scrubber):
        yield scan.finding("error", "manifest-raw-secret", _M_HIT, rel, line_no)
    for line_no, line in enumerate(text.split("\n"), start=1):
        if KIMI_RE.search(line) is not None:
            yield scan.finding("error", "manifest-kimi-reference", _M_KIMI, rel, line_no)
    for line_no, rule_id, message in local_path_hits(text):
        yield scan.finding("error", rule_id, message, rel, line_no)


def _path_findings(scan: _PluginScan, facts: ManifestFacts, doc: _Doc) -> Iterator[LintFinding]:
    for key in _PATH_KEYS:
        for path in _declared_paths(doc, key):
            if not is_relative_only(path):
                yield scan.finding("error", "manifest-path-not-relative", _M_PATH, facts.rel)
            elif key == "skills" and _skills_path_missing(
                scan.plugin_dir, posixpath.normpath(path)
            ):
                yield scan.finding("error", "manifest-skills-path-missing", _M_NO_SKILLS, facts.rel)


def _skills_path_missing(plugin_dir: Path, path: str) -> bool:
    match PosixFilesystemPort().resolve_contained(plugin_dir, path):
        case Error(_):
            return True
        case Ok(contained):
            return not contained.is_dir() or contained.is_symlink()


def _doc_findings(scan: _PluginScan, facts: ManifestFacts, doc: _Doc) -> Iterator[LintFinding]:
    if facts.name is None:
        yield scan.finding("error", "manifest-name-missing", _M_NO_NAME, facts.rel)
    if facts.version is None:
        yield scan.finding("warning", "manifest-version-missing", _M_NO_VERSION, facts.rel)
    yield from _path_findings(scan, facts, doc)


def _inspect_manifest(
    scan: _PluginScan, rel: str
) -> tuple[tuple[LintFinding, ...], ManifestFacts | None]:
    match PosixFilesystemPort().resolve_contained(scan.plugin_dir, rel):
        case Error(_):
            return ((scan.finding("error", "manifest-unreadable", _M_UNREADABLE, rel),), None)
        case Ok(path):
            read = PosixFilesystemPort().read_regular_utf8(path)
    if isinstance(read, Error):
        return ((scan.finding("error", "manifest-unreadable", _M_UNREADABLE, rel),), None)
    text = read.ok
    text_findings = tuple(_text_findings(scan, rel, text))
    doc = parse_structured(rel, text).default_value(None)
    if not is_mapping(doc):
        invalid = scan.finding("error", "manifest-invalid", _M_INVALID, rel)
        return ((*text_findings, invalid), None)
    facts = manifest_facts(rel, doc)
    return ((*text_findings, *_doc_findings(scan, facts, doc)), facts)


def _mismatches(
    scan: _PluginScan, declared: _Declared, rule_id: str, message: RedactedStr
) -> Iterator[LintFinding]:
    for rel, value in declared[1:]:
        if value != declared[0][1]:
            yield scan.finding("error", rule_id, message, rel)


def _parity_findings(scan: _PluginScan, facts: tuple[ManifestFacts, ...]) -> Iterator[LintFinding]:
    names: _Declared = tuple((f.rel, f.name) for f in facts if f.name is not None)
    versions: _Declared = tuple((f.rel, f.version) for f in facts if f.version is not None)
    skills: _Declared = tuple((f.rel, f.skills) for f in facts if f.skills is not None)
    yield from _mismatches(scan, names, "manifest-name-mismatch", _M_NAME)
    yield from _mismatches(scan, versions, "manifest-version-mismatch", _M_VERSION)
    yield from _mismatches(scan, skills, "manifest-skills-path-mismatch", _M_SKILLS)


def present_manifests(plugin_dir: Path) -> tuple[str, ...]:
    """Manifest paths (relative to `plugin_dir`) that exist, symlinks included."""
    return tuple(rel for rel in MANIFEST_FILES if os.path.lexists(plugin_dir / rel))


def check_plugin_manifests(
    plugin_dir: Path, root: Path, scrubber: SecretScrubberPort
) -> tuple[LintFinding, ...]:
    """Validate every present manifest, then compare name, version, and skills path parity."""
    scan = _PluginScan(plugin_dir=plugin_dir, root=root, scrubber=scrubber)
    inspected = tuple(_inspect_manifest(scan, rel) for rel in present_manifests(plugin_dir))
    facts = tuple(found for _, found in inspected if found is not None)
    own = tuple(finding for findings, _ in inspected for finding in findings)
    return (*own, *_parity_findings(scan, facts))
