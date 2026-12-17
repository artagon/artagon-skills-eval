"""Antigravity CLI (agy) agent target configuration enforcing strict 3-key plugin mode."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, StrictBool, model_validator

from artagon_agent_gen.domain.base import FrozenBase
from artagon_agent_gen.domain.primitives import (
    KebabSlug,
    SafeRelPath,
    SingleLineDescription,
)

type AntigravityScope = Literal["plugin", "workspace", "user"]
type AntigravityModelTier = Literal["inherit", "flash", "pro"]
type AntigravityCommandPolicy = Literal["off", "auto", "eager", "sandbox"]


class AntigravityTargetConfig(FrozenBase):
    """Antigravity CLI agent configuration (strict {name, description, model} in plugin scope)."""

    scope: AntigravityScope = "plugin"
    model: AntigravityModelTier = "inherit"
    emit_tools: StrictBool = False
    main_agent: StrictBool | None = Field(default=None, alias="mainAgent")
    subagent: StrictBool | None = None
    command_execution_policy: AntigravityCommandPolicy | None = Field(
        default=None,
        alias="commandExecutionPolicy",
    )
    skills: tuple[KebabSlug, ...] = ()
    plugins: tuple[KebabSlug, ...] = ()
    description_override: SingleLineDescription | None = None
    output_path: SafeRelPath | None = None

    @model_validator(mode="after")
    def _validate_plugin_scope(self) -> AntigravityTargetConfig:
        if self.scope != "plugin":
            return self
        has_extra = (
            self.emit_tools
            or self.main_agent is not None
            or self.subagent is not None
            or self.command_execution_policy is not None
            or bool(self.skills)
            or bool(self.plugins)
        )
        if has_extra:
            raise ValueError(
                "Antigravity plugin scope strictly permits {name, description, model} only"
            )
        return self


__all__ = [
    "AntigravityCommandPolicy",
    "AntigravityModelTier",
    "AntigravityScope",
    "AntigravityTargetConfig",
]
