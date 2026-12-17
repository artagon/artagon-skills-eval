"""Pure formatting scanners and idempotent safe mechanical fixes (CRLF -> LF, trailing WS)."""

from __future__ import annotations

from artagon_agent_gen.domain.lint.models import (
    LintFinding,
    LintSeverity,
    LintSpan,
    LintTargetFamily,
)


def scan_text_formatting(
    text: str,
    *,
    path: str,
    family: LintTargetFamily = LintTargetFamily.MARKDOWN,
) -> tuple[LintFinding, ...]:
    """Scan UTF-8 text for CR/CRLF line endings and trailing horizontal whitespace."""
    findings: list[LintFinding] = []
    if "\r" in text:
        first_cr = text.index("\r")
        lineno = text.count("\n", 0, first_cr) + 1
        line_start = text.rfind("\n", 0, first_cr) + 1
        col = first_cr - line_start + 1
        findings.append(
            LintFinding(
                rule_id="AG-FMT-001",
                code="crlf_line_ending",
                severity=LintSeverity.WARNING,
                path=path,
                message="CR/CRLF line endings detected; normalize to LF-only",
                span=LintSpan(line=lineno, column=col),
                family=family,
                fixable=True,
            )
        )
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    for lineno, line in enumerate(normalized.split("\n"), start=1):
        stripped = line.rstrip(" \t")
        if len(stripped) != len(line):
            findings.append(
                LintFinding(
                    rule_id="AG-FMT-002",
                    code="trailing_whitespace",
                    severity=LintSeverity.WARNING,
                    path=path,
                    message="Trailing horizontal whitespace detected at end of line",
                    span=LintSpan(
                        line=lineno,
                        column=len(stripped) + 1,
                        end_line=lineno,
                        end_column=len(line) + 1,
                    ),
                    family=family,
                    fixable=True,
                )
            )
    return tuple(findings)


def apply_safe_formatting_fixes(text: str) -> tuple[str, tuple[str, ...]]:
    """Apply safe mechanical fixes (CRLF -> LF, strip trailing spaces/tabs) idempotently."""
    applied: list[str] = []
    updated = text
    if "\r" in updated:
        updated = updated.replace("\r\n", "\n").replace("\r", "\n")
        applied.append("AG-FMT-001")
    lines = updated.split("\n")
    cleaned = [line.rstrip(" \t") for line in lines]
    if cleaned != lines:
        updated = "\n".join(cleaned)
        applied.append("AG-FMT-002")
    return updated, tuple(applied)


__all__ = [
    "apply_safe_formatting_fixes",
    "scan_text_formatting",
]
