"""Slash-command template and bundle ADTs for multi-harness command projection."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, StrictBool, field_validator, model_validator

from artagon_agent_gen.domain.agents.body import RoleBody
from artagon_agent_gen.domain.base import FrozenBase
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.harnesses.profile import HarnessProfile
from artagon_agent_gen.domain.primitives import (
    KebabSlug,
    SafeText,
    SingleLineDescription,
)
from artagon_agent_gen.domain.templates._types import (
    normalize_harness_targets,
    validate_single_line_tokens,
)
from artagon_agent_gen.shims.paths import check_no_control_or_surrogate


class CommandTemplate(FrozenBase):
    """Canonical reusable slash-command / prompt template across command-capable harnesses."""

    slug: KebabSlug
    description: SingleLineDescription
    argument_hint: SingleLineDescription | None = Field(default=None, alias="argument-hint")
    allowed_tools: tuple[SafeText, ...] = Field(default=(), alias="allowed-tools")
    model: SafeText | None = None
    disable_model_invocation: StrictBool = Field(
        default=False,
        alias="disable-model-invocation",
    )
    agent: KebabSlug | None = None
    tools: tuple[SafeText, ...] = ()
    body: RoleBody
    targets: tuple[HarnessId, ...] = ()

    @field_validator("targets", mode="before")
    @classmethod
    def _normalize_targets(cls, value: object) -> object:
        return normalize_harness_targets(value)

    @field_validator("allowed_tools", "tools")
    @classmethod
    def _validate_tool_tokens(cls, value: tuple[SafeText, ...]) -> tuple[SafeText, ...]:
        _ = validate_single_line_tokens(value, reject_duplicates=True)
        return value

    @field_validator("model")
    @classmethod
    def _validate_model_name(cls, value: SafeText | None) -> SafeText | None:
        if value is None:
            return None
        check_no_control_or_surrogate(value, allow_lf_tab=False)
        if not value.strip():
            raise ValueError("Command model must not be empty or whitespace-only")
        return value


class CommandBundle(FrozenBase):
    """Collection of canonical slash-command templates (schema command-gen/v1)."""

    schema_version: Literal["command-gen/v1"] = "command-gen/v1"
    name: KebabSlug
    commands: tuple[CommandTemplate, ...]

    @model_validator(mode="after")
    def _reject_duplicate_command_slugs(self) -> CommandBundle:
        slugs = [str(cmd.slug) for cmd in self.commands]
        if len(slugs) != len(set(slugs)):
            raise ValueError("CommandBundle must not contain duplicate command slugs")
        return self


def validate_command_for_harness(
    command: CommandTemplate,
    profile: HarnessProfile,
) -> tuple[str, ...]:
    """Validate command support on target harness and return non-fatal capability warnings."""
    if not profile.commands.supported:
        raise DomainError(
            "Target harness does not support slash commands",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )
    warnings: list[str] = []
    if command.allowed_tools and not profile.commands.supports_allowed_tools:
        warnings.append("Target harness ignores command allowed_tools metadata")
    if command.disable_model_invocation and not profile.commands.supports_disable_model_invocation:
        warnings.append("Target harness ignores command disable_model_invocation flag")
    return tuple(warnings)


__all__ = [
    "CommandBundle",
    "CommandTemplate",
    "validate_command_for_harness",
]
