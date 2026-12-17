"""Immutable domain ADTs for unified `agent-gen lint` diagnostics, rules, policies, and reports."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import StrictBool, StrictStr

from artagon_agent_gen.domain.base import FrozenModel
from artagon_agent_gen.domain.primitives import NonNegativeInt, PositiveInt

type LintFailOn = Literal["error", "warning"]
type LintOutputFormat = Literal["text", "json", "sarif"]


class LintSeverity(StrEnum):
    """Canonical severity level for unified lint findings."""

    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


class LintTargetFamily(StrEnum):
    """Auto-detected artifact family scanned by `agent-gen lint`."""

    SKILL = "skill"
    AGENT = "agent"
    RULE = "rule"
    COMMAND = "command"
    PLUGIN = "plugin"
    MARKDOWN = "markdown"
    SPEC = "spec"


class LintSpan(FrozenModel):
    """1-based line and Unicode-scalar column span within a source file."""

    line: PositiveInt
    column: PositiveInt
    end_line: PositiveInt | None = None
    end_column: PositiveInt | None = None


class LintRuleSpec(FrozenModel):
    """Immutable metadata describing one stable `agent-gen lint` rule."""

    rule_id: StrictStr
    alias: StrictStr
    legacy_code: StrictStr
    default_severity: LintSeverity
    description: StrictStr
    fixable: StrictBool = False


class LintFinding(FrozenModel):
    """Single structured lint finding carrying stable rule ID, severity, path, and optional span."""

    rule_id: StrictStr
    code: StrictStr
    severity: LintSeverity
    path: StrictStr
    message: StrictStr
    span: LintSpan | None = None
    family: LintTargetFamily = LintTargetFamily.MARKDOWN
    fixable: StrictBool = False

    def to_wire_dict(self) -> dict[str, object]:
        """Serialize finding into deterministic JSON-safe dictionary form."""
        out: dict[str, object] = {
            "rule_id": self.rule_id,
            "code": self.code,
            "severity": self.severity.value,
            "path": self.path,
            "message": self.message,
            "family": self.family.value,
            "fixable": self.fixable,
        }
        if self.span is not None:
            out["line"] = self.span.line
            out["column"] = self.span.column
            if self.span.end_line is not None:
                out["end_line"] = self.span.end_line
            if self.span.end_column is not None:
                out["end_column"] = self.span.end_column
        return out


class LintFixAction(FrozenModel):
    """Recorded safe mechanical fix action applied (or planned) through WriteRoot CAS."""

    path: StrictStr
    rule_id: StrictStr
    description: StrictStr
    applied: StrictBool = False

    def to_wire_dict(self) -> dict[str, object]:
        """Serialize fix action into deterministic JSON-safe dictionary form."""
        return {
            "path": self.path,
            "rule_id": self.rule_id,
            "description": self.description,
            "applied": self.applied,
        }


class LintPolicy(FrozenModel):
    """Resolved rule-selection and severity-override policy for a lint invocation."""

    select: frozenset[StrictStr] = frozenset()
    ignore: frozenset[StrictStr] = frozenset()
    deny: frozenset[StrictStr] = frozenset()
    warn: frozenset[StrictStr] = frozenset()
    allow: frozenset[StrictStr] = frozenset()
    fail_on: LintFailOn = "error"


class LintReport(FrozenModel):
    """Immutable aggregate report produced by unified `agent-gen lint`."""

    findings: tuple[LintFinding, ...] = ()
    fixes: tuple[LintFixAction, ...] = ()
    files_scanned: NonNegativeInt = 0
    schemas_verified: NonNegativeInt = 0
    families: tuple[LintTargetFamily, ...] = ()

    @property
    def error_count(self) -> int:
        """Count ERROR-severity findings."""
        return sum(1 for item in self.findings if item.severity is LintSeverity.ERROR)

    @property
    def warning_count(self) -> int:
        """Count WARNING-severity findings."""
        return sum(1 for item in self.findings if item.severity is LintSeverity.WARNING)

    @property
    def info_count(self) -> int:
        """Count INFO-severity findings."""
        return sum(1 for item in self.findings if item.severity is LintSeverity.INFO)

    def should_fail(self, fail_on: LintFailOn = "error") -> bool:
        """Return True when findings meet or exceed the configured fail-on severity threshold."""
        if fail_on == "warning":
            return self.error_count > 0 or self.warning_count > 0
        return self.error_count > 0

    def has_rule(self, rule_id: str) -> bool:
        """Return True when at least one finding carries the given canonical rule_id."""
        return any(item.rule_id == rule_id for item in self.findings)

    def to_wire_dict(self, *, fail_on: LintFailOn = "error") -> dict[str, object]:
        """Serialize report into deterministic JSON envelope payload."""
        return {
            "ok": not self.should_fail(fail_on),
            "files_scanned": self.files_scanned,
            "schemas_verified": self.schemas_verified,
            "families": [fam.value for fam in self.families],
            "error_count": self.error_count,
            "warning_count": self.warning_count,
            "info_count": self.info_count,
            "findings": [item.to_wire_dict() for item in self.findings],
            "fixes": [fix.to_wire_dict() for fix in self.fixes],
        }


__all__ = [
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
]
