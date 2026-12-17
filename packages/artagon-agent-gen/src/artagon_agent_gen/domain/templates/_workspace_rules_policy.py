"""Independent anti-self-weakening WorkspaceRulePolicy ADT and validator."""

from __future__ import annotations

import shlex
from typing import Annotated, Literal

from pydantic import AfterValidator, BeforeValidator, Field, StrictBool, model_validator

from artagon_agent_gen.domain.base import FrozenBase
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.primitives import NonNegativeInt, PositiveInt
from artagon_agent_gen.domain.templates._workspace_rules_models import (
    CODEX_MAX_POLICY_BYTES,
    WORKSPACE_RULE_POLICY_SCHEMA_VERSION,
    AgyAlwaysOn,
    ClaudeAlways,
    ProjectToken,
    RulePrefixToken,
    WorkspaceRule,
    WorkspaceRuleBundle,
    reject_non_sequence,
    validate_unique_strings,
)
from artagon_agent_gen.domain.templates.codex_execpolicy import (
    CODEX_DECISION_SEVERITY,
    CodexArgvVector,
    CodexDecision,
    RuleSlug,
    combined_codex_decision,
)
from artagon_agent_gen.domain.templates.rules import ANTIGRAVITY_MAX_RULE_BYTES


class RequiredCodexVector(FrozenBase):
    """Independent mandatory command decision pinned in WorkspaceRulePolicy."""

    argv: CodexArgvVector
    min_decision: CodexDecision


def _prefixes_overlap(left: tuple[str, ...], right: tuple[str, ...]) -> bool:
    return any(a.startswith(b) or b.startswith(a) for a in left for b in right)


def _check_slug_prefixes(
    slugs: tuple[str, ...],
    prefixes: tuple[str, ...],
    label: str,
) -> None:
    if prefixes and any(not slug.startswith(prefixes) for slug in slugs):
        raise ValueError(f"{label} must match declared prefixes")


class WorkspaceRulePolicy(FrozenBase):
    """Independent anti-self-weakening repository policy for workspace rules."""

    schema_version: Literal["rule-policy/v1"] = WORKSPACE_RULE_POLICY_SCHEMA_VERSION
    generic_prefixes: Annotated[
        tuple[RulePrefixToken, ...],
        BeforeValidator(reject_non_sequence),
        AfterValidator(validate_unique_strings),
    ] = ()
    project_prefixes: Annotated[
        tuple[RulePrefixToken, ...],
        BeforeValidator(reject_non_sequence),
        AfterValidator(validate_unique_strings),
    ] = ()
    codex_prefixes: Annotated[
        tuple[RulePrefixToken, ...],
        BeforeValidator(reject_non_sequence),
        AfterValidator(validate_unique_strings),
    ] = ()
    required_project_tokens: Annotated[
        tuple[ProjectToken, ...],
        BeforeValidator(reject_non_sequence),
        AfterValidator(validate_unique_strings),
    ] = ()
    require_paired_claude_and_antigravity: StrictBool = False
    required_rule_slugs: Annotated[
        tuple[RuleSlug, ...],
        BeforeValidator(reject_non_sequence),
        AfterValidator(validate_unique_strings),
    ] = ()
    required_always_on_slugs: Annotated[
        tuple[RuleSlug, ...],
        BeforeValidator(reject_non_sequence),
        AfterValidator(validate_unique_strings),
    ] = ()
    required_codex_policy_slugs: Annotated[
        tuple[RuleSlug, ...],
        BeforeValidator(reject_non_sequence),
        AfterValidator(validate_unique_strings),
    ] = ()
    require_non_empty_exec_policies: StrictBool = False
    allow_codex_allow_rules: StrictBool = False
    required_codex_vectors: tuple[RequiredCodexVector, ...] = ()
    min_codex_forbidden_rules: NonNegativeInt = 0
    min_codex_prompt_rules: NonNegativeInt = 0
    max_rule_bytes: Annotated[PositiveInt, Field(le=ANTIGRAVITY_MAX_RULE_BYTES)] = (
        ANTIGRAVITY_MAX_RULE_BYTES
    )
    max_codex_policy_bytes: Annotated[PositiveInt, Field(le=CODEX_MAX_POLICY_BYTES)] = (
        CODEX_MAX_POLICY_BYTES
    )

    @model_validator(mode="after")
    def _validate_policy_coherence(self) -> WorkspaceRulePolicy:
        if _prefixes_overlap(self.generic_prefixes, self.project_prefixes):
            raise ValueError("generic_prefixes and project_prefixes must be disjoint")
        _check_slug_prefixes(
            self.required_rule_slugs + self.required_always_on_slugs,
            self.generic_prefixes + self.project_prefixes,
            "required rule slugs",
        )
        _check_slug_prefixes(
            self.required_codex_policy_slugs,
            self.codex_prefixes,
            "required_codex_policy_slugs",
        )
        joined_vecs = tuple(shlex.join(item.argv) for item in self.required_codex_vectors)
        if len(frozenset(joined_vecs)) != len(joined_vecs):
            raise ValueError("required_codex_vectors must not contain duplicate command vectors")
        return self


def _check_rule_prefix_and_pairing(rule: WorkspaceRule, policy: WorkspaceRulePolicy) -> None:
    if policy.require_paired_claude_and_antigravity and (
        rule.claude is None or rule.antigravity is None
    ):
        raise DomainError(
            f"Rule {rule.slug} must declare both claude and antigravity activations",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
            details={"slug": rule.slug},
        )
    if not (policy.generic_prefixes or policy.project_prefixes):
        return
    expected = policy.generic_prefixes if rule.scope == "generic" else policy.project_prefixes
    if not expected or not rule.slug.startswith(expected):
        raise DomainError(
            f"Rule {rule.slug} violates prefix-to-scope policy for scope '{rule.scope}'",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
            details={"slug": rule.slug, "scope": rule.scope},
        )


def _check_codex_slugs_and_prefixes(
    bundle: WorkspaceRuleBundle,
    policy: WorkspaceRulePolicy,
) -> None:
    if policy.require_non_empty_exec_policies and not bundle.exec_policies:
        raise DomainError(
            "WorkspaceRuleBundle must declare at least one Codex exec_policy",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )
    present_codex = {item.slug for item in bundle.exec_policies}
    missing_codex = [s for s in policy.required_codex_policy_slugs if s not in present_codex]
    if missing_codex:
        raise DomainError(
            f"Missing required Codex exec_policy slugs: {', '.join(missing_codex)}",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
            details={"missing_codex_slugs": tuple(missing_codex)},
        )
    if policy.codex_prefixes:
        for item in bundle.exec_policies:
            if not item.slug.startswith(policy.codex_prefixes):
                raise DomainError(
                    f"Codex policy {item.slug} violates allowed codex_prefixes",
                    exit_code=ExitCode.POLICY,
                    reason_code=ReasonCode.POLICY_VIOLATION,
                    details={"slug": item.slug},
                )


def _check_required_always_on(
    bundle: WorkspaceRuleBundle,
    policy: WorkspaceRulePolicy,
) -> None:
    if not policy.required_always_on_slugs:
        return
    by_slug = {rule.slug: rule for rule in bundle.rules}
    for slug in policy.required_always_on_slugs:
        rule = by_slug.get(slug)
        if rule is None:
            raise DomainError(
                f"Bundle omits required always-on rule slug: {slug}",
                exit_code=ExitCode.POLICY,
                reason_code=ReasonCode.POLICY_VIOLATION,
                details={"slug": slug},
            )
        if not isinstance(rule.claude, ClaudeAlways) or not isinstance(
            rule.antigravity, AgyAlwaysOn
        ):
            raise DomainError(
                f"Required always-on rule {slug} must use Claude always and Antigravity always_on",
                exit_code=ExitCode.POLICY,
                reason_code=ReasonCode.POLICY_VIOLATION,
                details={"slug": slug},
            )


def _check_required_codex_vectors(bundle: WorkspaceRuleBundle, policy: WorkspaceRulePolicy) -> None:
    for req in policy.required_codex_vectors:
        actual = combined_codex_decision(bundle.exec_policies, req.argv)
        if actual is None or (
            CODEX_DECISION_SEVERITY[actual] < CODEX_DECISION_SEVERITY[req.min_decision]
        ):
            raise DomainError(
                "Codex exec_policies weaken or omit a policy-pinned required command guardrail",
                exit_code=ExitCode.POLICY,
                reason_code=ReasonCode.POLICY_VIOLATION,
                details={"min_decision": req.min_decision, "observed_decision": actual},
            )


def _check_codex_min_counts(decisions: tuple[str, ...], policy: WorkspaceRulePolicy) -> None:
    forbidden_count = decisions.count("forbidden")
    prompt_count = decisions.count("prompt")
    if forbidden_count < policy.min_codex_forbidden_rules:
        raise DomainError(
            "Codex exec_policies contain fewer forbidden rules than required by policy",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
            details={"observed": forbidden_count, "required": policy.min_codex_forbidden_rules},
        )
    if prompt_count < policy.min_codex_prompt_rules:
        raise DomainError(
            "Codex exec_policies contain fewer prompt rules than required by policy",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
            details={"observed": prompt_count, "required": policy.min_codex_prompt_rules},
        )


def _check_codex_decisions_and_vectors(
    bundle: WorkspaceRuleBundle, policy: WorkspaceRulePolicy
) -> None:
    all_rules = tuple(r for b in bundle.exec_policies for r in b.rules)
    if len(frozenset(r.pattern for r in all_rules)) != len(all_rules):
        raise DomainError(
            "Codex exec_policies must not repeat identical patterns across bundles",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )
    decisions = tuple(r.decision for r in all_rules)
    if not policy.allow_codex_allow_rules and "allow" in decisions:
        raise DomainError(
            "Codex exec_policies must not declare 'allow' rules under this policy",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )
    _check_codex_min_counts(decisions, policy)
    _check_required_codex_vectors(bundle, policy)


def validate_workspace_rule_bundle(
    bundle: WorkspaceRuleBundle,
    policy: WorkspaceRulePolicy | None = None,
) -> None:
    """Enforce independent anti-self-weakening repository policy against a rule bundle."""
    if policy is None:
        return
    missing_tokens = [
        tok for tok in policy.required_project_tokens if tok not in bundle.project_tokens
    ]
    if missing_tokens:
        raise DomainError(
            f"Bundle omits required project_tokens: {', '.join(missing_tokens)}",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
            details={"missing_project_tokens": tuple(missing_tokens)},
        )
    present_rules = {rule.slug for rule in bundle.rules}
    missing_rules = [s for s in policy.required_rule_slugs if s not in present_rules]
    if missing_rules:
        raise DomainError(
            f"Bundle omits required rule slugs: {', '.join(missing_rules)}",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
            details={"missing_rule_slugs": tuple(missing_rules)},
        )
    for rule in bundle.rules:
        _check_rule_prefix_and_pairing(rule, policy)
    _check_required_always_on(bundle, policy)
    _check_codex_slugs_and_prefixes(bundle, policy)
    _check_codex_decisions_and_vectors(bundle, policy)


__all__ = [
    "RequiredCodexVector",
    "WorkspaceRulePolicy",
    "validate_workspace_rule_bundle",
]
