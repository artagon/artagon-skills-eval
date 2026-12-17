"""Discriminated RuleActivation union, RuleTemplate, RuleBundle, and byte-budget checks."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Final, Literal

from pydantic import Field, field_validator, model_validator

from artagon_agent_gen.domain.agents.body import (
    MarkdownRoleBody,
    RoleBody,
    StructuredRoleBody,
    role_body_static_source_text,
)
from artagon_agent_gen.domain.base import FrozenBase
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.harnesses.profile import HarnessProfile
from artagon_agent_gen.domain.harnesses.registry import HARNESS_REGISTRY
from artagon_agent_gen.domain.primitives import (
    KebabSlug,
    SafeText,
    SingleLineDescription,
)
from artagon_agent_gen.domain.templates._types import (
    normalize_harness_targets,
    validate_single_line_tokens,
)

ANTIGRAVITY_MAX_RULE_BYTES: Final[int] = 24_000


class AlwaysApplyRule(FrozenBase):
    """Rule activated unconditionally for every session (zero default on kind tag)."""

    kind: Literal["always"]


class GlobScopedRule(FrozenBase):
    """Rule activated when edited or inspected paths match globs (zero default on kind tag)."""

    kind: Literal["glob"]
    globs: tuple[SafeText, ...] = Field(min_length=1)

    @field_validator("globs")
    @classmethod
    def _validate_globs(cls, value: tuple[SafeText, ...]) -> tuple[SafeText, ...]:
        _ = validate_single_line_tokens(value, reject_duplicates=True)
        return value


class ManualRule(FrozenBase):
    """Rule applied only when explicitly invoked by the operator (zero default on kind tag)."""

    kind: Literal["manual"]


type RuleActivation = Annotated[
    AlwaysApplyRule | GlobScopedRule | ManualRule,
    Field(discriminator="kind"),
]


def _rule_static_utf8_bytes(body: RoleBody) -> int | None:
    if isinstance(body, (MarkdownRoleBody, StructuredRoleBody)):
        return len(role_body_static_source_text(body).encode("utf-8"))
    return None


def _check_target_static_rule_budget(target: HarnessId, static_bytes: int) -> None:
    cap = HARNESS_REGISTRY[target].rules.max_file_bytes
    if cap is not None and static_bytes > cap:
        raise ValueError("Rule body exceeds target harness UTF-8 byte budget")


class RuleTemplate(FrozenBase):
    """Canonical project/plugin instruction rule template with target byte-budget enforcement."""

    slug: KebabSlug
    description: SingleLineDescription
    activation: RuleActivation
    body: RoleBody
    targets: tuple[HarnessId, ...] = ()

    @field_validator("targets", mode="before")
    @classmethod
    def _normalize_targets(cls, value: object) -> object:
        return normalize_harness_targets(value)

    @model_validator(mode="after")
    def _enforce_target_byte_budgets(self) -> RuleTemplate:
        static_bytes = _rule_static_utf8_bytes(self.body)
        if static_bytes is None:
            return self
        for target in self.targets:
            _check_target_static_rule_budget(target, static_bytes)
        return self


class RuleBundle(FrozenBase):
    """Collection of canonical rule templates (schema rule-gen/v1)."""

    schema_version: Literal["rule-gen/v1"] = "rule-gen/v1"
    name: KebabSlug
    rules: tuple[RuleTemplate, ...]

    @model_validator(mode="after")
    def _reject_duplicate_rule_slugs(self) -> RuleBundle:
        slugs = [str(rule.slug) for rule in self.rules]
        if len(slugs) != len(set(slugs)):
            raise ValueError("RuleBundle must not contain duplicate rule slugs")
        return self


@dataclass(frozen=True, slots=True, kw_only=True)
class ProjectedRule:
    """Immutable target projection summary for a validated RuleTemplate."""

    harness: HarnessId
    rule: RuleTemplate
    byte_length: int
    max_file_bytes: int | None
    warnings: tuple[str, ...] = ()


def project_rule_for_harness(
    rule: RuleTemplate,
    profile: HarnessProfile,
    *,
    rendered_text: str | None = None,
) -> ProjectedRule:
    """Project a RuleTemplate onto a HarnessProfile, failing closed on unsupported or oversized."""
    if not profile.rules.supported:
        raise DomainError(
            "Target harness does not support rules",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )
    text = rendered_text if rendered_text is not None else role_body_static_source_text(rule.body)
    byte_len = len(text.encode("utf-8"))
    cap = profile.rules.max_file_bytes
    if cap is not None and byte_len > cap:
        raise DomainError(
            "Rule body exceeds target harness UTF-8 byte budget",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )
    warnings: list[str] = []
    if isinstance(rule.activation, GlobScopedRule) and not profile.rules.supports_path_scoping:
        warnings.append("Target harness does not natively support glob-scoped rule activation")
    return ProjectedRule(
        harness=profile.harness_id,
        rule=rule,
        byte_length=byte_len,
        max_file_bytes=cap,
        warnings=tuple(warnings),
    )


__all__ = [
    "ANTIGRAVITY_MAX_RULE_BYTES",
    "AlwaysApplyRule",
    "GlobScopedRule",
    "ManualRule",
    "ProjectedRule",
    "RuleActivation",
    "RuleBundle",
    "RuleTemplate",
    "project_rule_for_harness",
]
