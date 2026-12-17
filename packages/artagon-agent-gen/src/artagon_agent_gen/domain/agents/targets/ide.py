"""IDE agent target configurations: Cursor subagents and Antigravity IDE shared-format agents."""

from __future__ import annotations

from artagon_agent_gen.domain.agents.targets.antigravity import AntigravityTargetConfig
from artagon_agent_gen.domain.base import FrozenBase
from artagon_agent_gen.domain.primitives import SafeRelPath, SingleLineDescription


class CursorTargetConfig(FrozenBase):
    """Cursor subagent target configuration (`.cursor/agents/<slug>.md`)."""

    model: SingleLineDescription = "inherit"
    description_override: SingleLineDescription | None = None
    output_path: SafeRelPath | None = None


class AntigravityIdeTargetConfig(AntigravityTargetConfig):
    """Antigravity IDE agent configuration (same wire shape as the Antigravity CLI format)."""


__all__ = [
    "AntigravityIdeTargetConfig",
    "CursorTargetConfig",
]
