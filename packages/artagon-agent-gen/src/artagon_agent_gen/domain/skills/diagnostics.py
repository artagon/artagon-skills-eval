"""Structured skill validation diagnostics, compliance profiles, and progressive metrics."""

from __future__ import annotations

from enum import StrEnum

from pydantic import StrictStr

from artagon_agent_gen.domain.base import FrozenModel
from artagon_agent_gen.domain.primitives import NonNegativeInt, PositiveInt


class SkillComplianceProfile(StrEnum):
    """Multi-tier validation profile controlling name, budget, and upload enforcement."""

    SPEC = "spec"
    PORTABLE = "portable"
    UPLOAD = "upload"
    ARTAGON = "artagon"


class DiagnosticSeverity(StrEnum):
    """Severity level for structured skill compliance and security diagnostics."""

    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


class SkillDiagnostic(FrozenModel):
    """Single immutable structured finding emitted by skill scanners and compliance checks."""

    severity: DiagnosticSeverity
    code: StrictStr
    path: StrictStr
    message: StrictStr
    line: PositiveInt | None = None
    column: PositiveInt | None = None


class ProgressiveDisclosureMetrics(FrozenModel):
    """Measured token, line, listing-budget, reference-depth, and upload-size metrics."""

    desc_chars: NonNegativeInt
    listing_chars: NonNegativeInt
    body_lines: NonNegativeInt
    est_tokens: NonNegativeInt
    file_count: NonNegativeInt
    total_bytes: NonNegativeInt
    max_ref_depth: NonNegativeInt


class SkillValidationReport(FrozenModel):
    """Immutable multi-finding compliance report with progressive disclosure metrics."""

    profile: SkillComplianceProfile
    skill_name: StrictStr | None = None
    diagnostics: tuple[SkillDiagnostic, ...] = ()
    metrics: ProgressiveDisclosureMetrics

    @property
    def ok(self) -> bool:
        """Return True iff the validation report contains zero ERROR diagnostics."""
        return self.error_count == 0

    @property
    def error_count(self) -> int:
        """Count ERROR-severity diagnostics."""
        return sum(1 for item in self.diagnostics if item.severity is DiagnosticSeverity.ERROR)

    @property
    def warning_count(self) -> int:
        """Count WARNING-severity diagnostics."""
        return sum(1 for item in self.diagnostics if item.severity is DiagnosticSeverity.WARNING)

    @property
    def info_count(self) -> int:
        """Count INFO-severity diagnostics."""
        return sum(1 for item in self.diagnostics if item.severity is DiagnosticSeverity.INFO)

    def by_severity(self, severity: DiagnosticSeverity) -> tuple[SkillDiagnostic, ...]:
        """Return all diagnostics matching the requested severity in deterministic order."""
        return tuple(item for item in self.diagnostics if item.severity is severity)

    def has_code(self, code: str) -> bool:
        """Return True iff at least one diagnostic carries the given machine code."""
        return any(item.code == code for item in self.diagnostics)


__all__ = [
    "DiagnosticSeverity",
    "ProgressiveDisclosureMetrics",
    "SkillComplianceProfile",
    "SkillDiagnostic",
    "SkillValidationReport",
]
