"""Frozen lint models shared by the Tier-0/1/2 skill linter."""

from __future__ import annotations

import re
import unicodedata
from typing import Final, Literal, Self

from expression import NOTHING, Option, Some, option
from pydantic import Field, ValidationError, model_validator

from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.primitives import (
    SKILL_ID_PATTERN,
    NonEmptyStr,
    NonNegInt,
    PositiveInt,
    RedactedStr,
    RelativeRepoPath,
    SkillId,
)
from artagon_eval_core.domain.types import FrozenModel

LintTier = Literal["tier0", "tier1", "tier2"]
LintSeverity = Literal["error", "warning"]

ALL_LINT_TIERS: Final[tuple[LintTier, ...]] = ("tier0", "tier1", "tier2")


class LintFinding(FrozenModel):
    """One redacted lint diagnostic; `message` never carries raw scanned content."""

    tier: LintTier
    severity: LintSeverity
    rule_id: NonEmptyStr
    skill_id: NullableOption[SkillId] = NOTHING
    rel_path: NullableOption[RelativeRepoPath] = NOTHING
    line: NullableOption[PositiveInt] = NOTHING
    message: RedactedStr


class SkillLintResult(FrozenModel):
    """All findings of one skill directory."""

    skill_id: NullableOption[SkillId]
    skill_dir: str
    passed: bool
    findings: tuple[LintFinding, ...]

    @model_validator(mode="after")
    def _passed_implies_no_errors(self) -> Self:
        if self.passed and count_severity(self.findings, "error") > 0:
            msg = "SkillLintResult.passed is true while error findings exist"
            raise ValueError(msg)
        return self


class LintReport(FrozenModel):
    """Aggregate lint outcome; counts are validated against the carried findings."""

    target_root: str
    tiers_run: tuple[LintTier, ...]
    skills_checked: NonNegInt
    passed_count: NonNegInt
    error_count: NonNegInt
    warning_count: NonNegInt
    results: tuple[SkillLintResult, ...]
    plugin_findings: tuple[LintFinding, ...] = ()
    passed: bool

    @model_validator(mode="after")
    def _counts_match_findings(self) -> Self:
        everything = all_findings(self.results, self.plugin_findings)
        expected = (
            len(self.results),
            sum(1 for result in self.results if result.passed),
            count_severity(everything, "error"),
            count_severity(everything, "warning"),
        )
        actual = (self.skills_checked, self.passed_count, self.error_count, self.warning_count)
        if actual != expected or (self.passed and self.error_count > 0):
            msg = "LintReport counters disagree with the carried findings"
            raise ValueError(msg)
        return self


class PortabilityBudget(FrozenModel):
    """Configurable SKILL.md size budgets; only the byte cap is an error."""

    max_skill_md_bytes: PositiveInt = 65_536
    max_skill_md_lines: PositiveInt = 800
    max_body_lines: PositiveInt = 500
    max_words: PositiveInt = 5_000


class LintOptions(FrozenModel):
    """Tier selection, budgets, and warning strictness of one lint run."""

    tiers: tuple[LintTier, ...] = ALL_LINT_TIERS
    budget: PortabilityBudget = Field(default_factory=PortabilityBudget)
    strict_warnings: bool = False

    @model_validator(mode="after")
    def _tiers_non_empty_unique(self) -> Self:
        if not self.tiers or len(set(self.tiers)) != len(self.tiers):
            msg = "LintOptions.tiers must name at least one tier and no tier twice"
            raise ValueError(msg)
        return self


DEFAULT_LINT_OPTIONS: Final[LintOptions] = LintOptions()


def skill_id_option(raw: str) -> Option[str]:
    """Return Some(normalized id) only for a valid kebab-case SkillId."""
    norm = unicodedata.normalize("NFKC", raw)
    valid = 1 <= len(norm) <= 64 and re.fullmatch(SKILL_ID_PATTERN, norm) is not None
    return Some(norm) if valid else NOTHING


def count_severity(findings: tuple[LintFinding, ...], severity: LintSeverity) -> int:
    return sum(1 for finding in findings if finding.severity == severity)


def all_findings(
    results: tuple[SkillLintResult, ...], plugin_findings: tuple[LintFinding, ...]
) -> tuple[LintFinding, ...]:
    return (*(f for result in results for f in result.findings), *plugin_findings)


def findings_pass(findings: tuple[LintFinding, ...], *, strict_warnings: bool) -> bool:
    """A finding set passes with zero errors (and zero warnings when strict)."""
    if count_severity(findings, "error") > 0:
        return False
    return not (strict_warnings and count_severity(findings, "warning") > 0)


def make_finding(
    *,
    tier: LintTier,
    severity: LintSeverity,
    rule_id: str,
    message: RedactedStr,
    skill_id: Option[str] = NOTHING,
    rel_path: str | None = None,
    line: int | None = None,
) -> LintFinding:
    """Build a finding; an unrepresentable path or line degrades to Nothing, never to a raise."""
    try:
        return LintFinding(
            tier=tier,
            severity=severity,
            rule_id=rule_id,
            skill_id=skill_id,
            rel_path=option.of_optional(rel_path),
            line=option.of_optional(line),
            message=message,
        )
    except ValidationError:
        return LintFinding(
            tier=tier, severity=severity, rule_id=rule_id, skill_id=skill_id, message=message
        )


def build_skill_result(
    skill_id: Option[str],
    skill_dir: str,
    findings: tuple[LintFinding, ...],
    *,
    strict_warnings: bool,
) -> SkillLintResult:
    return SkillLintResult(
        skill_id=skill_id,
        skill_dir=skill_dir,
        passed=findings_pass(findings, strict_warnings=strict_warnings),
        findings=findings,
    )


def build_report(
    target_root: str,
    options: LintOptions,
    results: tuple[SkillLintResult, ...],
    plugin_findings: tuple[LintFinding, ...] = (),
) -> LintReport:
    """Derive every counter from the findings so the report cannot disagree with itself."""
    everything = all_findings(results, plugin_findings)
    return LintReport(
        target_root=target_root,
        tiers_run=tuple(tier for tier in ALL_LINT_TIERS if tier in options.tiers),
        skills_checked=len(results),
        passed_count=sum(1 for result in results if result.passed),
        error_count=count_severity(everything, "error"),
        warning_count=count_severity(everything, "warning"),
        results=results,
        plugin_findings=plugin_findings,
        passed=findings_pass(everything, strict_warnings=options.strict_warnings),
    )
