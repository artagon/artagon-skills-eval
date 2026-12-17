"""Pure AST Markdown linting, stable rule policies, formatting checks, and SARIF 2.1.0."""

from __future__ import annotations

from artagon_agent_gen.domain.lint._link_graph import LinkGraph
from artagon_agent_gen.domain.lint.formatting import (
    apply_safe_formatting_fixes,
    scan_text_formatting,
)
from artagon_agent_gen.domain.lint.markdown_ast import (
    BrokenReferenceLink,
    DocIndex,
    MarkdownLink,
    gfm_heading_slug,
    index_markdown_document,
    resolve_confined_rel_link,
)
from artagon_agent_gen.domain.lint.models import (
    LintFailOn,
    LintFinding,
    LintFixAction,
    LintOutputFormat,
    LintPolicy,
    LintReport,
    LintRuleSpec,
    LintSeverity,
    LintSpan,
    LintTargetFamily,
)
from artagon_agent_gen.domain.lint.rules import (
    LINT_RULE_SPECS,
    RULES_BY_ALIAS,
    RULES_BY_ID,
    RULES_BY_LEGACY,
    STRICT_LINKS_RULE_IDS,
    apply_lint_policy,
    build_lint_policy,
    lookup_rule_by_legacy_code,
    resolve_rule_selector,
    skill_diagnostic_to_finding,
)
from artagon_agent_gen.domain.lint.sarif import (
    SARIF_SCHEMA_URI,
    SARIF_VERSION,
    TOOL_NAME,
    build_sarif_report,
)

__all__ = [
    "LINT_RULE_SPECS",
    "RULES_BY_ALIAS",
    "RULES_BY_ID",
    "RULES_BY_LEGACY",
    "SARIF_SCHEMA_URI",
    "SARIF_VERSION",
    "STRICT_LINKS_RULE_IDS",
    "TOOL_NAME",
    "BrokenReferenceLink",
    "DocIndex",
    "LinkGraph",
    "LintFailOn",
    "LintFinding",
    "LintFixAction",
    "LintOutputFormat",
    "LintPolicy",
    "LintReport",
    "LintRuleSpec",
    "LintSeverity",
    "LintSpan",
    "LintTargetFamily",
    "MarkdownLink",
    "apply_lint_policy",
    "apply_safe_formatting_fixes",
    "build_lint_policy",
    "build_sarif_report",
    "gfm_heading_slug",
    "index_markdown_document",
    "lookup_rule_by_legacy_code",
    "resolve_confined_rel_link",
    "resolve_rule_selector",
    "scan_text_formatting",
    "skill_diagnostic_to_finding",
]
