"""Pure frontmatter-resilient raw-source security, forbidden-path, and AST link fallback scanner."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import PurePosixPath

from artagon_agent_gen.domain.skills._compliance_links import (
    check_body_and_links,
    check_upload_caps,
)
from artagon_agent_gen.domain.skills.diagnostics import (
    DiagnosticSeverity,
    ProgressiveDisclosureMetrics,
    SkillComplianceProfile,
    SkillDiagnostic,
    SkillValidationReport,
)
from artagon_agent_gen.domain.skills.scanner import (
    find_forbidden_skill_path_components,
    scan_skill_content,
)
from artagon_agent_gen.domain.skills.template import SkillResourceFile
from artagon_agent_gen.shims.parsing import FrontmatterSplitError, split_frontmatter


def scan_resources_fallback(
    resources: Sequence[SkillResourceFile],
    profile: SkillComplianceProfile,
) -> tuple[int, list[SkillDiagnostic]]:
    """Scan bundled skill resources for forbidden paths, nested SKILL.md, Unicode, and secrets."""
    total_bytes = 0
    out: list[SkillDiagnostic] = []
    nested_sev = (
        DiagnosticSeverity.ERROR
        if profile is SkillComplianceProfile.UPLOAD
        else DiagnosticSeverity.WARNING
    )
    for res in resources:
        rel_str = str(res.rel_path)
        total_bytes += res.byte_size()
        bad_parts = find_forbidden_skill_path_components(rel_str)
        if bad_parts:
            out.append(
                SkillDiagnostic(
                    severity=DiagnosticSeverity.ERROR,
                    code="forbidden_path_component",
                    path=rel_str,
                    message=f"Forbidden skill path component(s): {', '.join(bad_parts)}",
                )
            )
        if PurePosixPath(rel_str).name == "SKILL.md":
            out.append(
                SkillDiagnostic(
                    severity=nested_sev,
                    code="nested_skill_md",
                    path=rel_str,
                    message="Nested SKILL.md rejected by upload surfaces; rename the nested file",
                )
            )
        text = res.text_content()
        if text is not None:
            out.extend(scan_skill_content(text, path=rel_str))
    return total_bytes, out


def _best_effort_body_slice(raw_text: str) -> tuple[str, int]:
    try:
        fm_text, body_text = split_frontmatter(raw_text)
    except FrontmatterSplitError:
        return raw_text, 0
    else:
        return body_text, fm_text.count("\n") + 2


def _decode_utf8_optional(raw_bytes: bytes) -> str | None:
    try:
        return raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return None


def build_resilient_failure_report(
    *,
    profile: SkillComplianceProfile,
    parse_error: SkillDiagnostic,
    raw_bytes: bytes | None,
    entry_str: str,
    resources: Sequence[SkillResourceFile],
    extra_diags: Sequence[SkillDiagnostic],
) -> SkillValidationReport:
    """Run raw-source Glassworm, secret, forbidden-path, and link scans despite parse failure."""
    res_bytes, res_diags = scan_resources_fallback(resources, profile)
    diags: list[SkillDiagnostic] = [*extra_diags, parse_error]
    body_lines = 0
    est_tokens = 0
    max_ref_depth = 0
    entry_bytes = 0 if raw_bytes is None else len(raw_bytes)
    if raw_bytes is not None:
        raw_text = _decode_utf8_optional(raw_bytes)
        if raw_text is not None:
            diags.extend(scan_skill_content(raw_text, path=entry_str))
            link_text, line_offset = _best_effort_body_slice(raw_text)
            resource_map = {str(res.rel_path): res for res in resources}
            body_lines, est_tokens, max_ref_depth, link_diags = check_body_and_links(
                link_text,
                resource_map,
                entry_path=entry_str,
                line_offset=line_offset,
            )
            diags.extend(link_diags)
    diags.extend(res_diags)
    file_count = (1 if raw_bytes is not None else 0) + len(resources)
    total_bytes = entry_bytes + res_bytes
    diags.extend(check_upload_caps(total_bytes, file_count, profile))
    return SkillValidationReport(
        profile=profile,
        skill_name=None,
        diagnostics=tuple(diags),
        metrics=ProgressiveDisclosureMetrics(
            desc_chars=0,
            listing_chars=0,
            body_lines=body_lines,
            est_tokens=est_tokens,
            file_count=file_count,
            total_bytes=total_bytes,
            max_ref_depth=max_ref_depth,
        ),
    )


__all__ = [
    "build_resilient_failure_report",
    "scan_resources_fallback",
]
