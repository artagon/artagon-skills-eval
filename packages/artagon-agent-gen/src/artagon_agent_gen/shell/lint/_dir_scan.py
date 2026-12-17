"""Single-file and artifact-level lint helpers backing `shell/lint/runner.py`."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Final

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.lint._link_graph import LinkGraph
from artagon_agent_gen.domain.lint.formatting import scan_text_formatting
from artagon_agent_gen.domain.lint.markdown_ast import DocIndex, index_markdown_document
from artagon_agent_gen.domain.lint.models import (
    LintFinding,
    LintFixAction,
    LintSeverity,
    LintTargetFamily,
)
from artagon_agent_gen.domain.lint.rules import skill_diagnostic_to_finding
from artagon_agent_gen.domain.primitives import RawSafeRelPath, SafeRelPath
from artagon_agent_gen.domain.result import AgentResult, Error, Ok, ok
from artagon_agent_gen.domain.skills.scanner import scan_skill_content
from artagon_agent_gen.ports.filesystem import ReadRoot, WriteFilesystemPort
from artagon_agent_gen.shell.lint._schema_matcher import validate_file_against_provider_schemas
from artagon_agent_gen.shell.lint._walk_helpers import (
    REQUIRED_PLUGIN_MANIFESTS,
    invalid_utf8_finding,
    list_files_under_dir,
    read_single_file_and_siblings,
)
from artagon_agent_gen.shell.lint.fixer import apply_fixes_under_root
from artagon_agent_gen.shell.lint.provider_schemas import ProviderSchemaCatalog
from artagon_agent_gen.shell.loaders.mcp import strict_yaml_loads
from artagon_agent_gen.shims.parsing import FrontmatterSplitError, split_frontmatter
from artagon_agent_gen.shims.paths import validate_safe_rel_path

PLUGIN_MANIFEST_RELS: Final[frozenset[str]] = REQUIRED_PLUGIN_MANIFESTS
_TEXT_SUFFIXES: Final[frozenset[str]] = frozenset(
    {".md", ".mdc", ".yaml", ".yml", ".json", ".toml", ".txt", ".sh", ".py"}
)
_SPEC_SUFFIXES: Final[frozenset[str]] = frozenset({".yaml", ".yml", ".json", ".toml"})


@dataclass(frozen=True, slots=True, kw_only=True)
class TargetScanOutcome:
    """Intermediate lint scan output for one CLI target path."""

    findings: tuple[LintFinding, ...]
    fixes: tuple[LintFixAction, ...]
    files_scanned: int
    families: frozenset[LintTargetFamily]


_FAMILY_DIR_MARKERS: Final[tuple[tuple[tuple[str, ...], LintTargetFamily], ...]] = (
    (("/skills/",), LintTargetFamily.SKILL),
    (("/agents/", "/cao-profiles/"), LintTargetFamily.AGENT),
    (("/rules/",), LintTargetFamily.RULE),
    (("/commands/",), LintTargetFamily.COMMAND),
)


def _classify_by_name_or_suffix(norm: str, name: str, suffix: str) -> LintTargetFamily | None:
    if name.casefold() == "skill.md":
        return LintTargetFamily.SKILL
    if norm.endswith(".agent.md"):
        return LintTargetFamily.AGENT
    if suffix == ".mdc":
        return LintTargetFamily.RULE
    if norm.endswith(".prompt.md"):
        return LintTargetFamily.COMMAND
    return None


def classify_file_family(rel_path: str) -> LintTargetFamily:
    """Infer target family (skill/agent/rule/command/plugin/spec/markdown) from relative path."""
    norm = f"/{rel_path.removeprefix('./').lstrip('/')}"
    name = PurePosixPath(rel_path).name
    suffix = PurePosixPath(rel_path).suffix.lower()
    direct = _classify_by_name_or_suffix(norm, name, suffix)
    if direct is not None:
        return direct
    for markers, fam in _FAMILY_DIR_MARKERS:
        if any(marker in norm for marker in markers):
            return fam
    if name == "hooks.json" or any(rel in rel_path for rel in PLUGIN_MANIFEST_RELS):
        return LintTargetFamily.PLUGIN
    return LintTargetFamily.SPEC if suffix in _SPEC_SUFFIXES else LintTargetFamily.MARKDOWN


def is_text_candidate(rel_path: str) -> bool:
    """Return True when a file suffix is eligible for text/formatting/security scanning."""
    return PurePosixPath(rel_path).suffix.lower() in _TEXT_SUFFIXES


@dataclass(frozen=True, slots=True, kw_only=True)
class DecodedTextStatus:
    """UTF-8 decode outcome for one confined file read."""

    text: str | None
    invalid_utf8: bool = False


def read_utf8_status(
    root: ReadRoot,
    rel_path: SafeRelPath,
    fs: WriteFilesystemPort,
) -> AgentResult[DecodedTextStatus]:
    """Read one confined file as UTF-8, distinguishing missing vs invalid-UTF-8 bytes."""
    snap_res = fs.read_snapshot(root, rel_path)
    if isinstance(snap_res, Error):
        return Error(snap_res.error)
    snap = snap_res.ok
    if not snap.exists or snap.content is None:
        return ok(DecodedTextStatus(text=None, invalid_utf8=False))
    try:
        return ok(DecodedTextStatus(text=snap.content.decode("utf-8"), invalid_utf8=False))
    except UnicodeDecodeError:
        return ok(DecodedTextStatus(text=None, invalid_utf8=True))


def read_utf8_from_root(
    root: ReadRoot,
    rel_path: SafeRelPath,
    fs: WriteFilesystemPort,
) -> AgentResult[str | None]:
    """Read one confined file as UTF-8, returning None for missing or binary files."""
    status_res = read_utf8_status(root, rel_path, fs)
    if isinstance(status_res, Error):
        return Error(status_res.error)
    return ok(status_res.ok.text)


def _strip_optional_frontmatter(
    raw_text: str,
    rel_path: str,
    family: LintTargetFamily,
    findings: list[LintFinding],
) -> tuple[str, int]:
    clean = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    if not clean.startswith("---\n"):
        return clean, 0
    try:
        fm_text, body_text = split_frontmatter(clean)
    except FrontmatterSplitError as exc:
        findings.append(
            LintFinding(
                rule_id="AG-FM-001",
                code="frontmatter_invalid",
                severity=LintSeverity.ERROR,
                path=rel_path,
                message=str(exc),
                family=family,
            )
        )
        return clean, 0
    try:
        _ = strict_yaml_loads(fm_text)
    except DomainError as exc:
        findings.append(
            LintFinding(
                rule_id="AG-FM-002",
                code="frontmatter_yaml_invalid",
                severity=LintSeverity.ERROR,
                path=rel_path,
                message=str(exc),
                family=family,
            )
        )
    return body_text, fm_text.count("\n") + 2


def scan_text_artifact(
    rel_path: str,
    raw_text: str,
    *,
    family: LintTargetFamily,
    catalog: ProviderSchemaCatalog | None,
    findings: list[LintFinding],
    md_docs: list[DocIndex],
    include_security: bool = True,
) -> None:
    """Run formatting, raw security, optional schema, and Markdown AST indexing on one file."""
    findings.extend(scan_text_formatting(raw_text, path=rel_path, family=family))
    if include_security:
        for diag in scan_skill_content(raw_text, path=rel_path):
            findings.append(skill_diagnostic_to_finding(diag, family=family))
    if catalog is not None:
        findings.extend(
            validate_file_against_provider_schemas(catalog, rel_path, raw_text, family=family)
        )
    if PurePosixPath(rel_path).suffix.lower() in (".md", ".mdc"):
        body_text, offset = _strip_optional_frontmatter(raw_text, rel_path, family, findings)
        md_docs.append(index_markdown_document(body_text, rel_path=rel_path, line_offset=offset))


def _scan_decoded_single_file(
    rel_name: SafeRelPath,
    raw_bytes: bytes,
    known: frozenset[str],
    family: LintTargetFamily,
    fixes: tuple[LintFixAction, ...],
    catalog: ProviderSchemaCatalog | None,
) -> TargetScanOutcome:
    try:
        raw_text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        err_findings = (
            (invalid_utf8_finding(str(rel_name), family),)
            if is_text_candidate(str(rel_name))
            else ()
        )
        return TargetScanOutcome(
            findings=err_findings, fixes=fixes, files_scanned=0, families=frozenset({family})
        )
    findings: list[LintFinding] = []
    md_docs: list[DocIndex] = []
    scan_text_artifact(
        str(rel_name), raw_text, family=family, catalog=catalog, findings=findings, md_docs=md_docs
    )
    if md_docs:
        _, link_findings = LinkGraph.from_docs(md_docs, known).evaluate(family=family)
        findings.extend(link_findings)
    return TargetScanOutcome(
        findings=tuple(findings), fixes=fixes, files_scanned=1, families=frozenset({family})
    )


def lint_single_file(
    file_path: Path,
    *,
    fix: bool,
    catalog: ProviderSchemaCatalog | None,
    fs: WriteFilesystemPort,
) -> AgentResult[TargetScanOutcome]:
    """Lint one confined regular file against its parent ReadRoot."""
    try:
        rel_name = RawSafeRelPath(validate_safe_rel_path(file_path.name))
    except ValueError:
        return Error(
            DomainError(
                "Invalid filename for lint target",
                exit_code=ExitCode.PATH_SAFETY,
                reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
            )
        )
    fixes: tuple[LintFixAction, ...] = ()
    if fix and is_text_candidate(file_path.name):
        fix_res = apply_fixes_under_root(file_path.parent, [(rel_name, str(rel_name))], fs=fs)
        match fix_res:
            case Error(error=err):
                return Error(err)
            case Ok(ok=applied):
                fixes = applied
    loaded = read_single_file_and_siblings(file_path.parent, rel_name, fs)
    match loaded:
        case Error(error=err):
            return Error(err)
        case Ok(ok=pair):
            raw_bytes, known = pair
    return ok(
        _scan_decoded_single_file(
            rel_name, raw_bytes, known, classify_file_family(str(file_path)), fixes, catalog
        )
    )


__all__ = [
    "PLUGIN_MANIFEST_RELS",
    "DecodedTextStatus",
    "TargetScanOutcome",
    "classify_file_family",
    "is_text_candidate",
    "lint_single_file",
    "list_files_under_dir",
    "read_utf8_from_root",
    "read_utf8_status",
    "scan_text_artifact",
]
