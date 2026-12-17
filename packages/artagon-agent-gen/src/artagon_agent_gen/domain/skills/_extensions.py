"""Typed per-harness SKILL.md extension models (Claude, Copilot, Kimi) and hook gate."""

from __future__ import annotations

from typing import Literal

from pydantic import AliasChoices, Field, StrictBool, StrictStr, field_validator

from artagon_agent_gen.domain.agents.targets.claude import EffortLevel
from artagon_agent_gen.domain.base import FrozenBase
from artagon_agent_gen.domain.collections import JsonValue, PersistentMap
from artagon_agent_gen.domain.config.scope import ConfigScope
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.harnesses.registry import HARNESS_REGISTRY
from artagon_agent_gen.domain.hooks.models import HookRule, OperatorTrustContext
from artagon_agent_gen.domain.hooks.projector import ProjectedHooks, project_hooks
from artagon_agent_gen.domain.primitives import (
    KebabSlug,
    SafeText,
    Sha256Hex,
    SingleLineDescription,
)


def validate_non_empty_tokens(values: tuple[SafeText, ...]) -> tuple[SafeText, ...]:
    """Reject empty or whitespace-only entries in tool, argument, or path tuples."""
    if any(not item.strip() for item in values):
        raise ValueError("Tool and argument entries must not be empty or whitespace-only")
    return values


class ClaudeSkillExtension(FrozenBase):
    """Typed Claude Code SKILL.md extension fields (typed HookRule, zero trust flags)."""

    when_to_use: SingleLineDescription | None = None
    argument_hint: SingleLineDescription | None = Field(
        default=None,
        validation_alias=AliasChoices("argument-hint", "argument_hint"),
        serialization_alias="argument-hint",
    )
    arguments: tuple[SafeText, ...] = ()
    disable_model_invocation: StrictBool | None = Field(
        default=None,
        validation_alias=AliasChoices("disable-model-invocation", "disable_model_invocation"),
        serialization_alias="disable-model-invocation",
    )
    user_invocable: StrictBool | None = Field(
        default=None,
        validation_alias=AliasChoices("user-invocable", "user_invocable"),
        serialization_alias="user-invocable",
    )
    disallowed_tools: tuple[SafeText, ...] = Field(
        default=(),
        validation_alias=AliasChoices("disallowed-tools", "disallowed_tools"),
        serialization_alias="disallowed-tools",
    )
    model: SingleLineDescription | None = None
    effort: EffortLevel | None = None
    context: Literal["fork"] | None = None
    agent: SingleLineDescription | None = None
    background: StrictBool | None = None
    hooks: tuple[HookRule, ...] = ()
    paths: tuple[SafeText, ...] = ()
    shell: Literal["bash", "powershell"] | None = None

    @field_validator("arguments", "disallowed_tools", "paths")
    @classmethod
    def _validate_entries(cls, value: tuple[SafeText, ...]) -> tuple[SafeText, ...]:
        return validate_non_empty_tokens(value)


class CopilotSkillExtension(FrozenBase):
    """Typed GitHub Copilot SKILL.md extension fields."""

    argument_hint: SingleLineDescription | None = Field(
        default=None,
        validation_alias=AliasChoices("argument-hint", "argument_hint"),
        serialization_alias="argument-hint",
    )
    allowed_tools: tuple[SafeText, ...] = Field(
        default=(),
        validation_alias=AliasChoices("allowed-tools", "allowed_tools"),
        serialization_alias="allowed-tools",
    )
    user_invocable: StrictBool = Field(
        default=True,
        validation_alias=AliasChoices("user-invocable", "user_invocable"),
        serialization_alias="user-invocable",
    )
    disable_model_invocation: StrictBool = Field(
        default=False,
        validation_alias=AliasChoices("disable-model-invocation", "disable_model_invocation"),
        serialization_alias="disable-model-invocation",
    )

    @field_validator("allowed_tools")
    @classmethod
    def _validate_allowed_tools(cls, value: tuple[SafeText, ...]) -> tuple[SafeText, ...]:
        return validate_non_empty_tokens(value)


class KimiSkillExtension(FrozenBase):
    """Typed Kimi Code SKILL.md extension fields."""

    type: Literal["prompt", "inline", "flow"] = "prompt"
    when_to_use: SingleLineDescription | None = Field(
        default=None,
        validation_alias=AliasChoices("whenToUse", "when_to_use"),
        serialization_alias="whenToUse",
    )
    disable_model_invocation: StrictBool | None = Field(
        default=None,
        validation_alias=AliasChoices("disableModelInvocation", "disable_model_invocation"),
        serialization_alias="disableModelInvocation",
    )
    arguments: tuple[SafeText, ...] | PersistentMap[StrictStr, JsonValue] = ()


def project_claude_skill_hooks(
    ext: ClaudeSkillExtension,
    *,
    bundle_name: KebabSlug | None,
    bundle_sha256: Sha256Hex | None,
    scope: ConfigScope,
    trust: OperatorTrustContext,
) -> ProjectedHooks | None:
    """Route ClaudeSkillExtension.hooks exclusively through the unified project_hooks gate."""
    if not ext.hooks:
        return None
    return project_hooks(
        ext.hooks,
        bundle_name=bundle_name,
        bundle_sha256=bundle_sha256,
        profile=HARNESS_REGISTRY[HarnessId.CLAUDE],
        scope=scope,
        trust=trust,
    )


__all__ = [
    "ClaudeSkillExtension",
    "CopilotSkillExtension",
    "KimiSkillExtension",
    "project_claude_skill_hooks",
    "validate_non_empty_tokens",
]
