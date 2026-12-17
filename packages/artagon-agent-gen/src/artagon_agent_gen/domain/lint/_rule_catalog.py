"""Static catalog of canonical `agent-gen lint` rule definitions and lookup indices."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

from artagon_agent_gen.domain.lint.models import LintRuleSpec, LintSeverity

LINT_RULE_SPECS: Final[tuple[LintRuleSpec, ...]] = (
    LintRuleSpec(
        rule_id="AG-LINK-001",
        alias="link-missing",
        legacy_code="link_missing",
        default_severity=LintSeverity.ERROR,
        description="Relative Markdown link target does not exist inside the confined root.",
    ),
    LintRuleSpec(
        rule_id="AG-LINK-002",
        alias="anchor-missing",
        legacy_code="anchor_missing",
        default_severity=LintSeverity.WARNING,
        description="Markdown heading anchor (#fragment) does not match any target heading.",
    ),
    LintRuleSpec(
        rule_id="AG-LINK-003",
        alias="link-escapes-root",
        legacy_code="link_escapes_skill_dir",
        default_severity=LintSeverity.WARNING,
        description="Relative Markdown link escapes the confined directory or uses an absolute path.",
    ),
    LintRuleSpec(
        rule_id="AG-LINK-004",
        alias="reference-depth-exceeded",
        legacy_code="reference_depth_exceeded",
        default_severity=LintSeverity.WARNING,
        description="Nested Markdown reference link exceeds one-hop progressive disclosure depth.",
    ),
    LintRuleSpec(
        rule_id="AG-LINK-005",
        alias="broken-reference-link",
        legacy_code="broken_reference_link",
        default_severity=LintSeverity.WARNING,
        description="Unresolved Markdown reference link label has no matching definition.",
    ),
    LintRuleSpec(
        rule_id="AG-UNI-001",
        alias="glassworm-unicode",
        legacy_code="hidden_unicode_critical",
        default_severity=LintSeverity.ERROR,
        description="Critical Glassworm hidden Unicode tags, bidi overrides, or surrogates detected.",
    ),
    LintRuleSpec(
        rule_id="AG-UNI-002",
        alias="invisible-unicode",
        legacy_code="hidden_unicode_warning",
        default_severity=LintSeverity.WARNING,
        description="Suspicious invisible or zero-width Unicode codepoints detected.",
    ),
    LintRuleSpec(
        rule_id="AG-SEC-001",
        alias="possible-secret",
        legacy_code="possible_secret",
        default_severity=LintSeverity.ERROR,
        description="Possible embedded API key, token, or private key material detected.",
    ),
    LintRuleSpec(
        rule_id="AG-SEC-002",
        alias="forbidden-path",
        legacy_code="forbidden_path_component",
        default_severity=LintSeverity.ERROR,
        description="Forbidden credential file or unsafe directory component inside bundle.",
    ),
    LintRuleSpec(
        rule_id="AG-FM-001",
        alias="frontmatter-invalid",
        legacy_code="frontmatter_invalid",
        default_severity=LintSeverity.ERROR,
        description="Markdown frontmatter delimiters are missing or malformed.",
    ),
    LintRuleSpec(
        rule_id="AG-FM-002",
        alias="frontmatter-yaml-invalid",
        legacy_code="frontmatter_yaml_invalid",
        default_severity=LintSeverity.ERROR,
        description="YAML frontmatter failed strict syntax or scalar validation.",
    ),
    LintRuleSpec(
        rule_id="AG-FM-003",
        alias="frontmatter-not-mapping",
        legacy_code="frontmatter_not_mapping",
        default_severity=LintSeverity.ERROR,
        description="YAML frontmatter root must be a key-value mapping.",
    ),
    LintRuleSpec(
        rule_id="AG-FMT-001",
        alias="crlf-line-ending",
        legacy_code="crlf_line_ending",
        default_severity=LintSeverity.WARNING,
        description="CR/CRLF line endings found; normalize to LF-only.",
        fixable=True,
    ),
    LintRuleSpec(
        rule_id="AG-FMT-002",
        alias="trailing-whitespace",
        legacy_code="trailing_whitespace",
        default_severity=LintSeverity.WARNING,
        description="Trailing spaces or tabs found at end of line.",
        fixable=True,
    ),
    LintRuleSpec(
        rule_id="AG-SCHEMA-001",
        alias="provider-schema-invalid",
        legacy_code="provider_schema_invalid",
        default_severity=LintSeverity.ERROR,
        description="Artifact failed offline Draft 2020-12 vendored provider JSON Schema check.",
    ),
    LintRuleSpec(
        rule_id="AG-SCHEMA-002",
        alias="schema-provenance-invalid",
        legacy_code="schema_provenance_invalid",
        default_severity=LintSeverity.ERROR,
        description="Vendored provider schema PROVENANCE.json SHA-256 or reference integrity failed.",
    ),
    LintRuleSpec(
        rule_id="AG-SKILL-001",
        alias="skill-compliance",
        legacy_code="skill_compliance",
        default_severity=LintSeverity.WARNING,
        description="Agent Skill compliance diagnostic emitted by multi-profile skill scanner.",
    ),
    LintRuleSpec(
        rule_id="AG-FS-001",
        alias="skipped-special-entry",
        legacy_code="skipped_special_entry",
        default_severity=LintSeverity.WARNING,
        description="Non-regular or hardlinked entry skipped during confined directory lint walk.",
    ),
    LintRuleSpec(
        rule_id="AG-FS-002",
        alias="invalid-utf8-file",
        legacy_code="invalid_utf8_file",
        default_severity=LintSeverity.WARNING,
        description="Text-candidate file could not be decoded as valid UTF-8 and was not scanned.",
    ),
)

RULES_BY_ID: Final[Mapping[str, LintRuleSpec]] = MappingProxyType(
    {spec.rule_id: spec for spec in LINT_RULE_SPECS}
)
RULES_BY_ALIAS: Final[Mapping[str, LintRuleSpec]] = MappingProxyType(
    {spec.alias: spec for spec in LINT_RULE_SPECS}
)
RULES_BY_LEGACY: Final[Mapping[str, LintRuleSpec]] = MappingProxyType(
    {spec.legacy_code: spec for spec in LINT_RULE_SPECS}
)
STRICT_LINKS_RULE_IDS: Final[frozenset[str]] = frozenset({"AG-LINK-001", "AG-LINK-002"})

__all__ = [
    "LINT_RULE_SPECS",
    "RULES_BY_ALIAS",
    "RULES_BY_ID",
    "RULES_BY_LEGACY",
    "STRICT_LINKS_RULE_IDS",
]
