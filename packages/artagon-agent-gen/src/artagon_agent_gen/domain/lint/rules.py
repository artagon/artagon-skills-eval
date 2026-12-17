"""Rule selector resolution, policy evaluation, and SkillDiagnostic conversion."""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from artagon_agent_gen.domain.errors import ExitCode, ReasonCode
from artagon_agent_gen.domain.lint._rule_catalog import (
    LINT_RULE_SPECS,
    RULES_BY_ALIAS,
    RULES_BY_ID,
    RULES_BY_LEGACY,
    STRICT_LINKS_RULE_IDS,
)
from artagon_agent_gen.domain.lint.models import (
    LintFailOn,
    LintFinding,
    LintPolicy,
    LintRuleSpec,
    LintSeverity,
    LintSpan,
    LintTargetFamily,
)
from artagon_agent_gen.domain.result import AgentResult, Error, Ok, fail, ok
from artagon_agent_gen.domain.skills.diagnostics import DiagnosticSeverity, SkillDiagnostic


def lookup_rule_by_legacy_code(code: str) -> LintRuleSpec:
    """Resolve a legacy SkillDiagnostic code to its canonical LintRuleSpec."""
    direct = RULES_BY_LEGACY.get(code)
    if direct is not None:
        return direct
    alias_match = RULES_BY_ALIAS.get(code.replace("_", "-"))
    if alias_match is not None:
        return alias_match
    return RULES_BY_ID["AG-SKILL-001"]


def resolve_rule_selector(token: str) -> AgentResult[frozenset[str]]:
    """Resolve a rule ID, hyphenated alias, snake_case code, or category prefix into rule IDs."""
    cleaned = token.strip()
    if not cleaned:
        return fail(
            "Empty lint rule selector is not allowed",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    upper = cleaned.upper()
    if upper in RULES_BY_ID:
        return ok(frozenset({upper}))
    lower = cleaned.lower()
    if lower in RULES_BY_ALIAS:
        return ok(frozenset({RULES_BY_ALIAS[lower].rule_id}))
    if lower in RULES_BY_LEGACY:
        return ok(frozenset({RULES_BY_LEGACY[lower].rule_id}))
    prefix = upper if upper.endswith("-") else f"{upper}-"
    matched = frozenset(rid for rid in RULES_BY_ID if rid.startswith(prefix))
    if matched:
        return ok(matched)
    return fail(
        f"Unknown lint rule selector: {cleaned!r}",
        exit_code=ExitCode.VALIDATION,
        reason_code=ReasonCode.VALIDATION_FAILED,
    )


def _expand_selectors(tokens: Iterable[str]) -> AgentResult[frozenset[str]]:
    resolved: set[str] = set()
    for raw in tokens:
        for part in raw.split(","):
            stripped = part.strip()
            if not stripped:
                continue
            item = resolve_rule_selector(stripped)
            match item:
                case Ok(ok=ids):
                    resolved.update(ids)
                case Error(error=err):
                    return Error(err)
    return ok(frozenset(resolved))


def build_lint_policy(
    *,
    select: Sequence[str] = (),
    ignore: Sequence[str] = (),
    deny: Sequence[str] = (),
    warn: Sequence[str] = (),
    allow: Sequence[str] = (),
    strict_links: bool = False,
    fail_on: LintFailOn = "error",
) -> AgentResult[LintPolicy]:
    """Resolve CLI rule selectors and `--strict-links` into a validated LintPolicy."""
    buckets: dict[str, frozenset[str]] = {}
    for name, raw_tokens in (
        ("select", select),
        ("ignore", ignore),
        ("deny", deny),
        ("warn", warn),
        ("allow", allow),
    ):
        res = _expand_selectors(raw_tokens)
        match res:
            case Ok(ok=ids):
                buckets[name] = ids
            case Error(error=err):
                return Error(err)
    deny_ids = buckets["deny"] | STRICT_LINKS_RULE_IDS if strict_links else buckets["deny"]
    return ok(
        LintPolicy(
            select=buckets["select"],
            ignore=buckets["ignore"],
            deny=deny_ids,
            warn=buckets["warn"],
            allow=buckets["allow"],
            fail_on=fail_on,
        )
    )


def _finding_with_policy(finding: LintFinding, policy: LintPolicy) -> LintFinding | None:
    rid = finding.rule_id
    if policy.select and rid not in policy.select:
        return None
    if rid in policy.ignore or rid in policy.allow:
        return None
    if rid in policy.warn:
        return finding.evolve(severity=LintSeverity.WARNING)
    if rid in policy.deny:
        return finding.evolve(severity=LintSeverity.ERROR)
    return finding


def apply_lint_policy(
    findings: Sequence[LintFinding],
    policy: LintPolicy,
) -> tuple[LintFinding, ...]:
    """Filter and adjust finding severities deterministically under a resolved LintPolicy."""
    out: list[LintFinding] = []
    for item in findings:
        adjusted = _finding_with_policy(item, policy)
        if adjusted is not None:
            out.append(adjusted)
    out.sort(
        key=lambda f: (
            f.path,
            f.span.line if f.span is not None else 0,
            f.span.column if f.span is not None else 0,
            f.rule_id,
            f.code,
            f.message,
        )
    )
    return tuple(out)


def skill_diagnostic_to_finding(
    diag: SkillDiagnostic,
    *,
    family: LintTargetFamily = LintTargetFamily.SKILL,
) -> LintFinding:
    """Convert a legacy SkillDiagnostic into a unified LintFinding with stable rule ID."""
    spec = lookup_rule_by_legacy_code(diag.code)
    severity_map = {
        DiagnosticSeverity.ERROR: LintSeverity.ERROR,
        DiagnosticSeverity.WARNING: LintSeverity.WARNING,
        DiagnosticSeverity.INFO: LintSeverity.INFO,
    }
    span = LintSpan(line=diag.line, column=diag.column or 1) if diag.line is not None else None
    return LintFinding(
        rule_id=spec.rule_id,
        code=diag.code,
        severity=severity_map[diag.severity],
        path=diag.path,
        message=diag.message,
        span=span,
        family=family,
        fixable=spec.fixable,
    )


__all__ = [
    "LINT_RULE_SPECS",
    "RULES_BY_ALIAS",
    "RULES_BY_ID",
    "RULES_BY_LEGACY",
    "STRICT_LINKS_RULE_IDS",
    "apply_lint_policy",
    "build_lint_policy",
    "lookup_rule_by_legacy_code",
    "resolve_rule_selector",
    "skill_diagnostic_to_finding",
]
