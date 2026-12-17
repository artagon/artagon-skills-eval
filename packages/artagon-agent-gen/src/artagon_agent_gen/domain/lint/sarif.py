"""Pure deterministic SARIF 2.1.0 serializer for unified `agent-gen lint` reports."""

from __future__ import annotations

from typing import Final

from artagon_agent_gen.domain.lint.models import (
    LintFinding,
    LintReport,
    LintRuleSpec,
    LintSeverity,
)
from artagon_agent_gen.domain.lint.rules import LINT_RULE_SPECS, RULES_BY_ID

SARIF_SCHEMA_URI: Final[str] = "https://json.schemastore.org/sarif-2.1.0.json"
SARIF_VERSION: Final[str] = "2.1.0"
TOOL_NAME: Final[str] = "artagon-agent-gen"


def _sarif_level(severity: LintSeverity) -> str:
    if severity is LintSeverity.ERROR:
        return "error"
    if severity is LintSeverity.WARNING:
        return "warning"
    return "note"


def _serialize_rule(spec: LintRuleSpec) -> dict[str, object]:
    return {
        "id": spec.rule_id,
        "name": spec.alias,
        "shortDescription": {"text": spec.description},
        "defaultConfiguration": {"level": _sarif_level(spec.default_severity)},
        "properties": {
            "legacy_code": spec.legacy_code,
            "fixable": spec.fixable,
        },
    }


def _serialize_result(finding: LintFinding) -> dict[str, object]:
    physical: dict[str, object] = {
        "artifactLocation": {"uri": finding.path},
    }
    if finding.span is not None:
        region: dict[str, object] = {
            "startLine": finding.span.line,
            "startColumn": finding.span.column,
        }
        if finding.span.end_line is not None:
            region["endLine"] = finding.span.end_line
        if finding.span.end_column is not None:
            region["endColumn"] = finding.span.end_column
        physical["region"] = region
    return {
        "ruleId": finding.rule_id,
        "level": _sarif_level(finding.severity),
        "message": {"text": finding.message},
        "locations": [{"physicalLocation": physical}],
        "properties": {
            "code": finding.code,
            "family": finding.family.value,
            "fixable": finding.fixable,
        },
    }


def build_sarif_report(
    report: LintReport,
    *,
    tool_version: str = "2.1.0",
) -> dict[str, object]:
    """Build a deterministic SARIF 2.1.0 JSON object from a unified LintReport."""
    active_rule_ids = sorted({item.rule_id for item in report.findings})
    rules = [
        _serialize_rule(RULES_BY_ID[rid]) if rid in RULES_BY_ID else _serialize_rule(spec)
        for rid in active_rule_ids
        for spec in (RULES_BY_ID.get(rid, LINT_RULE_SPECS[-1]),)
    ]
    return {
        "$schema": SARIF_SCHEMA_URI,
        "version": SARIF_VERSION,
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": TOOL_NAME,
                        "version": tool_version,
                        "rules": rules,
                    }
                },
                "results": [_serialize_result(item) for item in report.findings],
            }
        ],
    }


__all__ = [
    "SARIF_SCHEMA_URI",
    "SARIF_VERSION",
    "TOOL_NAME",
    "build_sarif_report",
]
