"""Pure Glassworm hidden-Unicode scanner, credential scanner, path hygiene, and compliance."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import PurePosixPath

from artagon_agent_gen.domain.agents.body import role_body_static_source_text
from artagon_agent_gen.domain.skills._compliance import (
    check_frontmatter_keys_and_fields,
    check_name_compliance,
    collect_frontmatter_texts,
)
from artagon_agent_gen.domain.skills._compliance_desc import (
    CLAUDE_LISTING_MAX_CHARS,
    CODEX_LISTING_MAX_CHARS,
    SKILL_DESCRIPTION_MAX_CHARS,
    check_description_compliance,
)
from artagon_agent_gen.domain.skills._compliance_links import (
    BODY_LINES_WARN_MAX,
    BODY_TOKENS_WARN_MAX,
    CLAUDE_UPLOAD_BYTES_MAX,
    MAX_REF_DEPTH_WARN,
    OPENAI_UPLOAD_BYTES_MAX,
    OPENAI_UPLOAD_FILES_MAX,
    check_body_and_links,
    check_upload_caps,
)
from artagon_agent_gen.domain.skills._scanner_tables import (
    CREDENTIAL_PATTERNS,
    DOC_PROSE_SUFFIXES,
    FORBIDDEN_COMPONENT_PREFIXES,
    FORBIDDEN_CREDENTIAL_FILES,
    FORBIDDEN_CREDENTIAL_SUFFIXES,
    FORBIDDEN_SKILL_COMPONENTS,
    PLACEHOLDER_EXEMPT_RE,
    scan_line_hidden_unicode,
)
from artagon_agent_gen.domain.skills.diagnostics import (
    DiagnosticSeverity,
    ProgressiveDisclosureMetrics,
    SkillComplianceProfile,
    SkillDiagnostic,
    SkillValidationReport,
)
from artagon_agent_gen.domain.skills.frontmatter import (
    ClaudeSkillExtension,
    ParsedSkillFrontmatter,
    SkillFrontmatterSpec,
    parsed_from_spec,
)
from artagon_agent_gen.domain.skills.template import SkillResourceFile, SkillTemplate


def scan_hidden_unicode(text: str, *, path: str = "SKILL.md") -> tuple[SkillDiagnostic, ...]:
    """Scan text for Glassworm critical (ERROR) and invisible warning (WARNING) Unicode."""
    if text.isascii():
        return ()
    findings: list[SkillDiagnostic] = []
    for lineno, line in enumerate(text.split("\n"), start=1):
        if not line.isascii():
            findings.extend(scan_line_hidden_unicode(line, lineno, path))
    return tuple(findings)


def scan_skill_secrets(text: str, *, path: str = "SKILL.md") -> tuple[SkillDiagnostic, ...]:
    """Scan text for credential patterns while exempting explicit placeholder markers."""
    findings: list[SkillDiagnostic] = []
    for label, pattern in CREDENTIAL_PATTERNS:
        for match in pattern.finditer(text):
            if PLACEHOLDER_EXEMPT_RE.search(match.group(0)) is not None:
                continue
            start = match.start()
            lineno = text.count("\n", 0, start) + 1
            line_start = text.rfind("\n", 0, start) + 1
            column = start - line_start + 1
            findings.append(
                SkillDiagnostic(
                    severity=DiagnosticSeverity.ERROR,
                    code="possible_secret",
                    path=path,
                    line=lineno,
                    column=column,
                    message=f"Possible {label} detected; never embed credentials in skills",
                )
            )
    return tuple(findings)


def scan_skill_content(text: str, *, path: str = "SKILL.md") -> tuple[SkillDiagnostic, ...]:
    """Run both Glassworm hidden-Unicode and credential scanners on skill text content."""
    return scan_hidden_unicode(text, path=path) + scan_skill_secrets(text, path=path)


def is_forbidden_skill_path_component(component: str) -> bool:
    """Return True when a single lexical path component is forbidden inside APM/skill bundles."""
    folded = component.casefold()
    if folded in FORBIDDEN_SKILL_COMPONENTS or folded in FORBIDDEN_CREDENTIAL_FILES:
        return True
    if any(folded.startswith(prefix) for prefix in FORBIDDEN_COMPONENT_PREFIXES):
        return True
    if folded.startswith("token") and folded.endswith(".json"):
        return True
    if folded.startswith("credentials.") and not folded.endswith(DOC_PROSE_SUFFIXES):
        return True
    return folded.endswith(FORBIDDEN_CREDENTIAL_SUFFIXES)


def find_forbidden_skill_path_components(rel_path: str) -> tuple[str, ...]:
    """Return all forbidden lexical components in a POSIX relative path."""
    return tuple(part for part in rel_path.split("/") if is_forbidden_skill_path_component(part))


def _scan_resources(
    resources: Sequence[SkillResourceFile],
    profile: SkillComplianceProfile,
) -> tuple[int, list[SkillDiagnostic]]:
    total_res_bytes = 0
    out: list[SkillDiagnostic] = []
    nested_sev = (
        DiagnosticSeverity.ERROR
        if profile is SkillComplianceProfile.UPLOAD
        else DiagnosticSeverity.WARNING
    )
    for res in resources:
        rel_str = str(res.rel_path)
        total_res_bytes += res.byte_size()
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
    return total_res_bytes, out


def evaluate_skill_compliance(
    frontmatter: SkillFrontmatterSpec | ParsedSkillFrontmatter,
    body_text: str,
    dir_name: str,
    resources: Sequence[SkillResourceFile] = (),
    profile: SkillComplianceProfile = SkillComplianceProfile.PORTABLE,
    *,
    claude_ext: ClaudeSkillExtension | None = None,
) -> SkillValidationReport:
    """Evaluate multi-profile skill compliance, security scans, and progressive disclosure."""
    parsed = (
        parsed_from_spec(frontmatter, claude_ext=claude_ext)
        if isinstance(frontmatter, SkillFrontmatterSpec)
        else frontmatter
    )
    diagnostics: list[SkillDiagnostic] = []
    diagnostics.extend(check_frontmatter_keys_and_fields(parsed, profile))
    diagnostics.extend(check_name_compliance(parsed.name, dir_name, profile))
    desc_chars, listing_chars, desc_diags = check_description_compliance(parsed, profile)
    diagnostics.extend(desc_diags)

    resource_map = {str(res.rel_path): res for res in resources}
    body_lines, est_tokens, max_ref_depth, body_diags = check_body_and_links(
        body_text,
        resource_map,
    )
    diagnostics.extend(body_diags)

    fm_texts = collect_frontmatter_texts(parsed)
    for fm_text in fm_texts:
        diagnostics.extend(scan_skill_content(fm_text, path="SKILL.md"))
    diagnostics.extend(scan_skill_content(body_text, path="SKILL.md"))

    res_bytes, res_diags = _scan_resources(resources, profile)
    diagnostics.extend(res_diags)

    fm_bytes = sum(len(txt.encode("utf-8", errors="surrogatepass")) for txt in fm_texts)
    total_bytes = fm_bytes + len(body_text.encode("utf-8", errors="surrogatepass")) + res_bytes
    file_count = 1 + len(resources)
    diagnostics.extend(check_upload_caps(total_bytes, file_count, profile))

    return SkillValidationReport(
        profile=profile,
        skill_name=parsed.name,
        diagnostics=tuple(diagnostics),
        metrics=ProgressiveDisclosureMetrics(
            desc_chars=desc_chars,
            listing_chars=listing_chars,
            body_lines=body_lines,
            est_tokens=est_tokens,
            file_count=file_count,
            total_bytes=total_bytes,
            max_ref_depth=max_ref_depth,
        ),
    )


def evaluate_skill_template(
    template: SkillTemplate,
    *,
    dir_name: str | None = None,
    profile: SkillComplianceProfile = SkillComplianceProfile.PORTABLE,
) -> SkillValidationReport:
    """Evaluate compliance for a complete SkillTemplate using its static body text."""
    resolved_dir = str(template.frontmatter.name) if dir_name is None else dir_name
    return evaluate_skill_compliance(
        template.frontmatter,
        role_body_static_source_text(template.body),
        resolved_dir,
        template.resources,
        profile,
        claude_ext=template.claude_ext,
    )


__all__ = [
    "BODY_LINES_WARN_MAX",
    "BODY_TOKENS_WARN_MAX",
    "CLAUDE_LISTING_MAX_CHARS",
    "CLAUDE_UPLOAD_BYTES_MAX",
    "CODEX_LISTING_MAX_CHARS",
    "FORBIDDEN_CREDENTIAL_FILES",
    "FORBIDDEN_CREDENTIAL_SUFFIXES",
    "FORBIDDEN_SKILL_COMPONENTS",
    "MAX_REF_DEPTH_WARN",
    "OPENAI_UPLOAD_BYTES_MAX",
    "OPENAI_UPLOAD_FILES_MAX",
    "SKILL_DESCRIPTION_MAX_CHARS",
    "evaluate_skill_compliance",
    "evaluate_skill_template",
    "find_forbidden_skill_path_components",
    "is_forbidden_skill_path_component",
    "scan_hidden_unicode",
    "scan_skill_content",
    "scan_skill_secrets",
]
