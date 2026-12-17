"""Internal pure evaluators for skill description budgets and Artagon authoring style."""

from __future__ import annotations

import re
from typing import Final

from artagon_agent_gen.domain.skills._compliance import make_diag
from artagon_agent_gen.domain.skills.diagnostics import (
    DiagnosticSeverity,
    SkillComplianceProfile,
    SkillDiagnostic,
)
from artagon_agent_gen.domain.skills.frontmatter import ParsedSkillFrontmatter
from artagon_agent_gen.domain.skills.names import XML_TAG_RE

SKILL_DESCRIPTION_MAX_CHARS: Final[int] = 1024
CLAUDE_LISTING_MAX_CHARS: Final[int] = 1536
CODEX_LISTING_MAX_CHARS: Final[int] = 8000

_FIRST_SECOND_PERSON_RE: Final[re.Pattern[str]] = re.compile(
    r"(^|[.!?]\s+)(I|I'm|I'll|We|You|You'll|You can)\b"
)
_EXCLUSION_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(do not use|don't use|not for|never use for)\b",
    re.IGNORECASE,
)


def _check_artagon_description_style(desc: str) -> list[SkillDiagnostic]:
    out: list[SkillDiagnostic] = []
    if _FIRST_SECOND_PERSON_RE.search(desc) is not None:
        out.append(
            make_diag(
                DiagnosticSeverity.WARNING,
                "description_person",
                "SKILL.md",
                "'description' uses first or second person; prefer third person",
            )
        )
    if _EXCLUSION_RE.search(desc) is None:
        out.append(
            make_diag(
                DiagnosticSeverity.WARNING,
                "description_missing_exclusion",
                "SKILL.md",
                "'description' lacks a negative boundary ('Do not use for ...')",
            )
        )
    lowered = desc.lower()
    if "use when" not in lowered and "use for" not in lowered:
        out.append(
            make_diag(
                DiagnosticSeverity.WARNING,
                "description_missing_trigger",
                "SKILL.md",
                "'description' lacks an activation trigger ('Use when ...')",
            )
        )
    return out


def check_description_compliance(
    parsed: ParsedSkillFrontmatter,
    profile: SkillComplianceProfile,
) -> tuple[int, int, list[SkillDiagnostic]]:
    """Validate description length, XML tags, Claude/Codex listing budgets, and Artagon style."""
    raw_desc = parsed.description
    if not raw_desc or not raw_desc.strip():
        return (
            0,
            0,
            [
                make_diag(
                    DiagnosticSeverity.ERROR,
                    "description_missing",
                    "SKILL.md",
                    "'description' is required and must be a non-empty string",
                )
            ],
        )
    desc = " ".join(raw_desc.split())
    desc_chars = len(desc)
    when_val = parsed.extensions.get("when_to_use")
    when_chars = (
        len(" ".join(when_val.split())) if isinstance(when_val, str) and when_val.strip() else 0
    )
    listing_chars = desc_chars + when_chars
    out: list[SkillDiagnostic] = []
    if desc_chars > SKILL_DESCRIPTION_MAX_CHARS:
        out.append(
            make_diag(
                DiagnosticSeverity.ERROR,
                "description_too_long",
                "SKILL.md",
                f"'description' is {desc_chars} chars; spec limit is {SKILL_DESCRIPTION_MAX_CHARS}",
            )
        )
    if XML_TAG_RE.search(desc) is not None:
        out.append(
            make_diag(
                DiagnosticSeverity.ERROR,
                "description_xml_tag",
                "SKILL.md",
                "'description' must not contain XML tags",
            )
        )
    if listing_chars > CLAUDE_LISTING_MAX_CHARS:
        out.append(
            make_diag(
                DiagnosticSeverity.WARNING,
                "claude_listing_budget_exceeded",
                "SKILL.md",
                f"Listing size is {listing_chars} chars; Claude Code truncates at {CLAUDE_LISTING_MAX_CHARS}",
            )
        )
    if listing_chars > CODEX_LISTING_MAX_CHARS:
        out.append(
            make_diag(
                DiagnosticSeverity.WARNING,
                "codex_listing_budget_exceeded",
                "SKILL.md",
                f"Listing size is {listing_chars} chars; Codex budget is {CODEX_LISTING_MAX_CHARS}",
            )
        )
    if profile is SkillComplianceProfile.ARTAGON:
        out.extend(_check_artagon_description_style(desc))
    return desc_chars, listing_chars, out


__all__ = [
    "CLAUDE_LISTING_MAX_CHARS",
    "CODEX_LISTING_MAX_CHARS",
    "SKILL_DESCRIPTION_MAX_CHARS",
    "check_description_compliance",
]
