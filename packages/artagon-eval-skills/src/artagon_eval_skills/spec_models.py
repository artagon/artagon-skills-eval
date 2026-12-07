"""Validated public records for the Agent Skills specification adapter."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

from expression import NOTHING
from pydantic import Field

from artagon_eval_core import domain as _d


class SkillFrontmatter(_d.FrozenModel):
    """Frozen Tier-0 agentskills.io manifest produced exclusively by spec_adapter."""

    name: _d.SkillId
    description: Annotated[str, Field(min_length=1, max_length=1024)]
    license: _d.NullableOption[_d.NonEmptyStr] = NOTHING
    compatibility: _d.NullableOption[Annotated[str, Field(min_length=1, max_length=500)]] = NOTHING
    allowed_tools: tuple[_d.NonEmptyStr, ...] = ()
    metadata: _d.PersistentMap[str, str] = Field(default_factory=_d.empty_persistent_map)
    disable_model_invocation: _d.NullableOption[bool] = NOTHING
    user_invocable: _d.NullableOption[bool] = NOTHING
    body_markdown: str
    skill_dir: Path
    skill_rel_dir: _d.NullableOption[_d.RelativeRepoPath] = NOTHING
