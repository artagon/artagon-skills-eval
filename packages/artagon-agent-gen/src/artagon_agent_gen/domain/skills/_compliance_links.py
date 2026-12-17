"""Internal pure body-budget, AST Markdown link/reference-depth, and upload-cap evaluators."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

from artagon_agent_gen.domain.lint._link_graph import LinkGraph
from artagon_agent_gen.domain.lint.markdown_ast import DocIndex, index_markdown_document
from artagon_agent_gen.domain.lint.models import LintFinding, LintSeverity, LintTargetFamily
from artagon_agent_gen.domain.skills._compliance import make_diag, upload_severity
from artagon_agent_gen.domain.skills.diagnostics import (
    DiagnosticSeverity,
    SkillComplianceProfile,
    SkillDiagnostic,
)
from artagon_agent_gen.domain.skills.template import SkillResourceFile

BODY_LINES_WARN_MAX: Final[int] = 500
BODY_TOKENS_WARN_MAX: Final[int] = 5000
MAX_REF_DEPTH_WARN: Final[int] = 1
CLAUDE_UPLOAD_BYTES_MAX: Final[int] = 30 * 1024 * 1024
OPENAI_UPLOAD_BYTES_MAX: Final[int] = 50 * 1024 * 1024
OPENAI_UPLOAD_FILES_MAX: Final[int] = 500

_SEVERITY_TO_SKILL: Final[Mapping[LintSeverity, DiagnosticSeverity]] = MappingProxyType(
    {
        LintSeverity.ERROR: DiagnosticSeverity.ERROR,
        LintSeverity.WARNING: DiagnosticSeverity.WARNING,
        LintSeverity.INFO: DiagnosticSeverity.INFO,
    }
)


def _finding_to_skill_diag(finding: LintFinding) -> SkillDiagnostic:
    return SkillDiagnostic(
        severity=_SEVERITY_TO_SKILL[finding.severity],
        code=finding.code,
        path=finding.path,
        message=finding.message,
        line=finding.span.line if finding.span is not None else None,
        column=finding.span.column if finding.span is not None else None,
    )


def _walk_reference_links(
    body_text: str,
    resource_map: Mapping[str, SkillResourceFile],
    out: list[SkillDiagnostic],
    *,
    entry_path: str = "SKILL.md",
    line_offset: int = 0,
) -> int:
    docs: list[DocIndex] = [
        index_markdown_document(body_text, rel_path=entry_path, line_offset=line_offset)
    ]
    for rel_path, resource in sorted(resource_map.items()):
        if not rel_path.endswith(".md"):
            continue
        text = resource.text_content()
        if text is not None:
            docs.append(index_markdown_document(text, rel_path=rel_path))
    known = frozenset({entry_path, *resource_map.keys()})
    graph = LinkGraph.from_docs(docs, known)
    max_depth, findings = graph.evaluate(
        entry_path=entry_path,
        family=LintTargetFamily.SKILL,
        check_all_docs=False,
    )
    out.extend(_finding_to_skill_diag(item) for item in findings)
    return max_depth


def check_body_and_links(
    body_text: str,
    resource_map: Mapping[str, SkillResourceFile],
    *,
    entry_path: str = "SKILL.md",
    line_offset: int = 0,
) -> tuple[int, int, int, list[SkillDiagnostic]]:
    """Measure body lines, token estimate, and AST Markdown link/reference depth."""
    body_lines = 0 if not body_text else body_text.count("\n") + 1
    est_tokens = len(body_text) // 4
    out: list[SkillDiagnostic] = []
    if body_lines > BODY_LINES_WARN_MAX:
        out.append(
            make_diag(
                DiagnosticSeverity.WARNING,
                "body_lines_exceeded",
                entry_path,
                f"SKILL.md body has {body_lines} lines; keep under {BODY_LINES_WARN_MAX}",
            )
        )
    if est_tokens > BODY_TOKENS_WARN_MAX:
        out.append(
            make_diag(
                DiagnosticSeverity.WARNING,
                "body_tokens_exceeded",
                entry_path,
                f"SKILL.md body is ~{est_tokens} tokens; keep under {BODY_TOKENS_WARN_MAX}",
            )
        )
    max_depth = _walk_reference_links(
        body_text,
        resource_map,
        out,
        entry_path=entry_path,
        line_offset=line_offset,
    )
    return body_lines, est_tokens, max_depth, out


def check_upload_caps(
    total_bytes: int,
    file_count: int,
    profile: SkillComplianceProfile,
) -> list[SkillDiagnostic]:
    """Enforce Claude 30 MiB, OpenAI 50 MiB, and 500-file upload surface limits."""
    if profile is SkillComplianceProfile.SPEC:
        return []
    sev = upload_severity(profile)
    out: list[SkillDiagnostic] = []
    if total_bytes > CLAUDE_UPLOAD_BYTES_MAX:
        out.append(
            make_diag(
                sev,
                "claude_upload_bytes_exceeded",
                ".",
                f"Skill bundle is {total_bytes} bytes; Claude upload limit is 30 MiB",
            )
        )
    if total_bytes > OPENAI_UPLOAD_BYTES_MAX:
        out.append(
            make_diag(
                sev,
                "openai_upload_bytes_exceeded",
                ".",
                f"Skill bundle is {total_bytes} bytes; OpenAI upload limit is 50 MiB",
            )
        )
    if file_count > OPENAI_UPLOAD_FILES_MAX:
        out.append(
            make_diag(
                sev,
                "openai_upload_files_exceeded",
                ".",
                f"Skill bundle has {file_count} files; OpenAI hosted limit is {OPENAI_UPLOAD_FILES_MAX}",
            )
        )
    return out


__all__ = [
    "BODY_LINES_WARN_MAX",
    "BODY_TOKENS_WARN_MAX",
    "CLAUDE_UPLOAD_BYTES_MAX",
    "MAX_REF_DEPTH_WARN",
    "OPENAI_UPLOAD_BYTES_MAX",
    "OPENAI_UPLOAD_FILES_MAX",
    "check_body_and_links",
    "check_upload_caps",
]
