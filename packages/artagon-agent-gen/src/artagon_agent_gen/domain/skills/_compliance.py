"""Internal pure evaluators for skill frontmatter keys, fields, and 3-tier names."""

from __future__ import annotations

import unicodedata

from artagon_agent_gen.domain.skills.diagnostics import (
    DiagnosticSeverity,
    SkillComplianceProfile,
    SkillDiagnostic,
)
from artagon_agent_gen.domain.skills.frontmatter import (
    KNOWN_EXTENSION_KEYS,
    SKILL_COMPATIBILITY_MAX_LENGTH,
    ParsedSkillFrontmatter,
)
from artagon_agent_gen.domain.skills.names import (
    UPLOAD_RESERVED_SUBSTRINGS,
    XML_TAG_RE,
    validate_portable_skill_name,
    validate_spec_skill_name,
)


def make_diag(
    severity: DiagnosticSeverity,
    code: str,
    path: str,
    message: str,
) -> SkillDiagnostic:
    """Construct a SkillDiagnostic with concise call sites."""
    return SkillDiagnostic(severity=severity, code=code, path=path, message=message)


def upload_severity(profile: SkillComplianceProfile) -> DiagnosticSeverity:
    """Return ERROR for UPLOAD profile and WARNING for non-upload profiles."""
    if profile is SkillComplianceProfile.UPLOAD:
        return DiagnosticSeverity.ERROR
    return DiagnosticSeverity.WARNING


def _check_optional_spec_fields(parsed: ParsedSkillFrontmatter) -> list[SkillDiagnostic]:
    out: list[SkillDiagnostic] = []
    if parsed.compatibility is not None:
        if not parsed.compatibility.strip():
            out.append(
                make_diag(
                    DiagnosticSeverity.ERROR,
                    "compatibility_empty",
                    "SKILL.md",
                    "'compatibility' must be a non-empty string",
                )
            )
        elif len(parsed.compatibility) > SKILL_COMPATIBILITY_MAX_LENGTH:
            out.append(
                make_diag(
                    DiagnosticSeverity.ERROR,
                    "compatibility_too_long",
                    "SKILL.md",
                    f"'compatibility' exceeds the {SKILL_COMPATIBILITY_MAX_LENGTH}-char spec limit",
                )
            )
    if parsed.metadata is not None:
        for key in sorted(parsed.metadata):
            if not isinstance(parsed.metadata[key], str):
                out.append(
                    make_diag(
                        DiagnosticSeverity.ERROR,
                        "metadata_non_string",
                        "SKILL.md",
                        f"'metadata.{key}' value must be a string",
                    )
                )
    if parsed.allowed_tools is not None:
        out.append(
            make_diag(
                DiagnosticSeverity.INFO,
                "allowed_tools_experimental",
                "SKILL.md",
                "'allowed-tools' is Experimental in agentskills.io; host support varies",
            )
        )
    return out


def check_frontmatter_keys_and_fields(
    parsed: ParsedSkillFrontmatter,
    profile: SkillComplianceProfile,
) -> list[SkillDiagnostic]:
    """Validate extension keys, compatibility length, metadata value types, and type errors."""
    out: list[SkillDiagnostic] = [
        make_diag(
            DiagnosticSeverity.ERROR,
            "frontmatter_field_type",
            "SKILL.md",
            f"Frontmatter field '{field}' has an invalid value type",
        )
        for field in parsed.type_errors
    ]
    for key in sorted(parsed.extensions):
        if key == "hooks" and profile in (
            SkillComplianceProfile.PORTABLE,
            SkillComplianceProfile.UPLOAD,
        ):
            out.append(
                make_diag(
                    DiagnosticSeverity.ERROR,
                    "portable_hooks_forbidden",
                    "SKILL.md",
                    "Frontmatter 'hooks' is forbidden in portable and upload skill profiles",
                )
            )
        elif key in KNOWN_EXTENSION_KEYS:
            out.append(
                make_diag(
                    DiagnosticSeverity.WARNING,
                    "extension_frontmatter_key",
                    "SKILL.md",
                    f"'{key}' is a harness extension key, not a core agentskills.io spec key",
                )
            )
        else:
            out.append(
                make_diag(
                    DiagnosticSeverity.WARNING,
                    "unknown_frontmatter_key",
                    "SKILL.md",
                    f"'{key}' is not a recognized agentskills.io frontmatter key",
                )
            )
    out.extend(_check_optional_spec_fields(parsed))
    return out


def _check_name_tier_rules(
    name: str,
    profile: SkillComplianceProfile,
) -> list[SkillDiagnostic]:
    out: list[SkillDiagnostic] = []
    try:
        _ = validate_spec_skill_name(name)
    except ValueError:
        out.append(
            make_diag(
                DiagnosticSeverity.ERROR,
                "name_invalid_spec",
                "SKILL.md",
                "'name' violates agentskills.io NFKC lowercase skill name rules",
            )
        )
    if profile is not SkillComplianceProfile.SPEC:
        try:
            _ = validate_portable_skill_name(name)
        except ValueError:
            out.append(
                make_diag(
                    DiagnosticSeverity.ERROR,
                    "name_invalid_portable",
                    "SKILL.md",
                    "'name' must be strict ASCII kebab-case for portable distribution",
                )
            )
        lowered = name.lower()
        if any(sub in lowered for sub in UPLOAD_RESERVED_SUBSTRINGS):
            out.append(
                make_diag(
                    upload_severity(profile),
                    "name_reserved_upload",
                    "SKILL.md",
                    "'name' contains reserved vendor substring rejected by hosted upload APIs",
                )
            )
    return out


def check_name_compliance(
    name: str | None,
    dir_name: str,
    profile: SkillComplianceProfile,
) -> list[SkillDiagnostic]:
    """Check 3-tier skill name rules, XML tags, and NFKC directory-name parity."""
    if not name or not name.strip():
        return [
            make_diag(
                DiagnosticSeverity.ERROR,
                "name_missing",
                "SKILL.md",
                "'name' is required and must be a non-empty string",
            )
        ]
    out: list[SkillDiagnostic] = []
    if XML_TAG_RE.search(name) is not None:
        out.append(
            make_diag(
                DiagnosticSeverity.ERROR,
                "name_xml_tag",
                "SKILL.md",
                "'name' must not contain XML tags",
            )
        )
    out.extend(_check_name_tier_rules(name, profile))
    if unicodedata.normalize("NFKC", name) != unicodedata.normalize("NFKC", dir_name):
        out.append(
            make_diag(
                DiagnosticSeverity.ERROR,
                "name_dir_mismatch",
                "SKILL.md",
                "'name' must match the parent skill directory name (NFKC)",
            )
        )
    return out


def collect_frontmatter_texts(parsed: ParsedSkillFrontmatter) -> tuple[str, ...]:
    """Extract all textual frontmatter values for hidden-Unicode and credential scanning."""
    texts: list[str] = []
    for item in (parsed.name, parsed.description, parsed.license, parsed.compatibility):
        if item is not None:
            texts.append(item)
    if parsed.metadata is not None:
        for val in parsed.metadata.values():
            if isinstance(val, str):
                texts.append(val)
    when_val = parsed.extensions.get("when_to_use")
    if isinstance(when_val, str):
        texts.append(when_val)
    return tuple(texts)


__all__ = [
    "check_frontmatter_keys_and_fields",
    "check_name_compliance",
    "collect_frontmatter_texts",
    "make_diag",
    "upload_severity",
]
