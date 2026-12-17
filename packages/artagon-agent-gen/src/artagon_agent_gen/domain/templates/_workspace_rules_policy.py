"""Independent anti-self-weakening WorkspaceRulePolicy ADT and validator."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import AfterValidator, BeforeValidator, Field, StrictBool, model_validator

from artagon_agent_gen.domain.base import FrozenBase
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.primitives import NonNegativeInt, PositiveInt
from artagon_agent_gen.domain.templates._workspace_rules_models import (
    CODEX_MAX_POLICY_BYTES,
    WORKSPACE_RULE_POLICY_SCHEMA_VERSION,
    ProjectToken,
    RulePrefixToken,
    WorkspaceRule,
    WorkspaceRuleBundle,
    reject_non_sequence,
    validate_unique_strings,
)
from artagon_agent_gen.domain.templates.codex_execpolicy import RuleSlug
from artagon_agent_gen.domain.templates.rules import ANTIGRAVITY_MAX_RULE_BYTES


def _prefixes_overlap(left: tuple[str, ...], right: tuple[str, ...]) -> bool:
    return any(a.startswith(b) or b.startswith(a) for a in left for b in right)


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
    required_codex_policy_slugs: Annotated[
        tuple[RuleSlug, ...],
        BeforeValidator(reject_non_sequence),
        AfterValidator(validate_unique_strings),
    ] = ()
    require_non_empty_exec_policies: StrictBool = False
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
        all_rule_prefixes = self.generic_prefixes + self.project_prefixes
        if all_rule_prefixes:
            for slug in self.required_rule_slugs:
                if not slug.startswith(all_rule_prefixes):
                    raise ValueError("required_rule_slugs must match declared rule prefixes")
        if self.codex_prefixes:
            for slug in self.required_codex_policy_slugs:
                if not slug.startswith(self.codex_prefixes):
                    raise ValueError("required_codex_policy_slugs must match codex_prefixes")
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


def _check_codex_rule_counts(
    bundle: WorkspaceRuleBundle,
    policy: WorkspaceRulePolicy,
) -> None:
    forbidden_count = sum(
        1 for b in bundle.exec_policies for r in b.rules if r.decision == "forbidden"
    )
    prompt_count = sum(1 for b in bundle.exec_policies for r in b.rules if r.decision == "prompt")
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
    _check_codex_slugs_and_prefixes(bundle, policy)
    _check_codex_rule_counts(bundle, policy)


__all__ = [
    "WorkspaceRulePolicy",
    "validate_workspace_rule_bundle",
]
