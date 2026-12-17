"""Kimi Code, OpenCode, and Gemini CLI agent target configurations."""

from __future__ import annotations

import re
from typing import Annotated, Final, Literal

from pydantic import (
    AfterValidator,
    BeforeValidator,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    model_validator,
)

from artagon_agent_gen.domain.agents.targets.claude import PositiveTurns
from artagon_agent_gen.domain.base import FiniteFloat, FrozenBase, _reject_bool
from artagon_agent_gen.domain.primitives import (
    AgentSlug,
    LoopbackOrHttpsUrl,
    SafeRelPath,
    SingleLineDescription,
)

_OPENCODE_COLOR_RE: Final[re.Pattern[str]] = re.compile(
    r"\A(?:#[0-9A-Fa-f]{6}|primary|secondary|accent|success|warning|error|info)\Z"
)

type UnitIntervalFloat = Annotated[FiniteFloat, Field(ge=0.0, le=1.0)]
type SamplingTempFloat = Annotated[FiniteFloat, Field(ge=0.0, le=2.0)]
type GeminiTimeoutMins = Annotated[StrictInt, BeforeValidator(_reject_bool), Field(ge=1, le=240)]


def _validate_opencode_color(value: str) -> str:
    if _OPENCODE_COLOR_RE.fullmatch(value) is None:
        raise ValueError("OpenCode color must be #RRGGBB or a valid semantic color token")
    return value


type OpenCodeColor = Annotated[StrictStr, AfterValidator(_validate_opencode_color)]


class KimiTargetConfig(FrozenBase):
    """Kimi Code 2.7.2 Markdown agent configuration (reuse_claude_md or standalone_md)."""

    when_to_use: SingleLineDescription | None = Field(default=None, alias="whenToUse")
    override: StrictBool = False
    model_preference: Literal["primary", "secondary"] | None = None
    subagents: tuple[AgentSlug, ...] | None = None
    emit_standalone_md: StrictBool = False
    emit_legacy_yaml: StrictBool = False
    description_override: SingleLineDescription | None = None
    output_path: SafeRelPath | None = None


class OpenCodeTargetConfig(FrozenBase):
    """OpenCode 1.19.x Markdown agent configuration."""

    mode: Literal["primary", "subagent", "all"] = "subagent"
    model: SingleLineDescription | None = None
    temperature: UnitIntervalFloat | None = None
    top_p: UnitIntervalFloat | None = None
    steps: PositiveTurns | None = None
    disable: StrictBool | None = None
    hidden: StrictBool | None = None
    color: OpenCodeColor | None = None
    description_override: SingleLineDescription | None = None
    output_path: SafeRelPath | None = None


class GeminiTargetConfig(FrozenBase):
    """Gemini CLI 0.71.x Markdown subagent configuration."""

    kind: Literal["local", "remote"] = "local"
    model: SingleLineDescription = "inherit"
    temperature: SamplingTempFloat = 1.0
    max_turns: PositiveTurns = 30
    timeout_mins: GeminiTimeoutMins = 10
    agent_card_url: LoopbackOrHttpsUrl | None = None
    description_override: SingleLineDescription | None = None
    output_path: SafeRelPath | None = None

    @model_validator(mode="after")
    def _validate_remote_card(self) -> GeminiTargetConfig:
        if self.kind == "remote" and self.agent_card_url is None:
            raise ValueError("Gemini CLI kind='remote' requires agent_card_url")
        return self


__all__ = [
    "GeminiTargetConfig",
    "GeminiTimeoutMins",
    "KimiTargetConfig",
    "OpenCodeColor",
    "OpenCodeTargetConfig",
    "SamplingTempFloat",
    "UnitIntervalFloat",
]
