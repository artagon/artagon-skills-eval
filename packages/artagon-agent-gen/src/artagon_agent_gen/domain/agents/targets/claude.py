"""Scope-discriminated Claude Code agent target configurations and hook trust routing."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BeforeValidator, Field, StrictBool, StrictInt, field_validator

from artagon_agent_gen.domain.base import FrozenBase, _reject_bool
from artagon_agent_gen.domain.config.scope import CliJsonScope, ProjectScope, UserScope
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.harnesses.registry import HARNESS_REGISTRY
from artagon_agent_gen.domain.hooks.models import HookRule, OperatorTrustContext
from artagon_agent_gen.domain.hooks.projector import ProjectedHooks, project_hooks
from artagon_agent_gen.domain.mcp.policy import ActiveMcpServerKey
from artagon_agent_gen.domain.primitives import (
    KebabSlug,
    NonEmptyPrompt,
    SafeRelPath,
    Sha256Hex,
    SingleLineDescription,
)

type EffortLevel = Literal["low", "medium", "high", "xhigh", "max"]
type PositiveTurns = Annotated[StrictInt, BeforeValidator(_reject_bool), Field(ge=1, le=200)]
type AutoCompactWindow = Annotated[
    StrictInt,
    BeforeValidator(_reject_bool),
    Field(ge=100_000, le=1_000_000),
]
type ClaudeColor = Literal[
    "red",
    "blue",
    "green",
    "yellow",
    "purple",
    "orange",
    "pink",
    "cyan",
]
type ClaudePermissionMode = Literal[
    "default",
    "manual",
    "acceptEdits",
    "auto",
    "dontAsk",
    "bypassPermissions",
    "plan",
]


class ClaudeExperimentalConfig(FrozenBase):
    """Claude file-only experimental frontmatter block."""

    cache_ttl: Literal["5m", "1h"] = Field(alias="cacheTtl")


class _ClaudeCommonConfig(FrozenBase):
    """Shared validated fields across Claude plugin, standalone, and cli_json scopes."""

    model: SingleLineDescription | None = "inherit"
    effort: EffortLevel | None = None
    max_turns: PositiveTurns | None = Field(default=None, alias="maxTurns")
    auto_compact_window: AutoCompactWindow | None = Field(
        default=None,
        alias="autoCompactWindow",
    )
    skills: tuple[KebabSlug, ...] = ()
    memory: Literal["user", "project", "local"] | None = None
    background: StrictBool | None = None
    omit_claude_md: StrictBool | None = Field(default=None, alias="omitClaudeMd")
    isolation: Literal["worktree"] | None = None
    disallowed_tools_extra: tuple[SingleLineDescription, ...] = ()
    description_override: SingleLineDescription | None = None
    output_path: SafeRelPath | None = None

    @field_validator("skills")
    @classmethod
    def _validate_skills_cap(cls, value: tuple[KebabSlug, ...]) -> tuple[KebabSlug, ...]:
        if len(value) > 32:
            raise ValueError("Claude skills preload list exceeds max 32 items")
        if len(set(value)) != len(value):
            raise ValueError("Claude skills list must not contain duplicates")
        return value


class ClaudePluginConfig(_ClaudeCommonConfig):
    """Claude plugin-scoped agent config structurally forbidding ignored plugin fields.

    Plugin-loaded agents omit permissionMode, mcpServers, hooks, and initialPrompt.
    """

    scope: Literal["plugin"]
    color: ClaudeColor | None = None
    experimental: ClaudeExperimentalConfig | None = None


class ClaudeStandaloneConfig(_ClaudeCommonConfig):
    """Claude project/user file-scoped agent config carrying typed HookRules."""

    scope: Literal["project", "user"]
    color: ClaudeColor | None = None
    experimental: ClaudeExperimentalConfig | None = None
    permission_mode: ClaudePermissionMode | None = Field(default=None, alias="permissionMode")
    mcp_servers: tuple[ActiveMcpServerKey, ...] | None = Field(default=None, alias="mcpServers")
    hooks: tuple[HookRule, ...] = ()
    initial_prompt: NonEmptyPrompt | None = Field(default=None, alias="initialPrompt")


class ClaudeCliJsonConfig(_ClaudeCommonConfig):
    """Claude `--agents` CLI JSON ephemeral agent config (forbids file-only fields)."""

    scope: Literal["cli_json"]
    permission_mode: ClaudePermissionMode | None = Field(default=None, alias="permissionMode")
    mcp_servers: tuple[ActiveMcpServerKey, ...] | None = Field(default=None, alias="mcpServers")
    hooks: tuple[HookRule, ...] = ()
    initial_prompt: NonEmptyPrompt | None = Field(default=None, alias="initialPrompt")


type ClaudeTargetConfig = Annotated[
    ClaudePluginConfig | ClaudeStandaloneConfig | ClaudeCliJsonConfig,
    Field(discriminator="scope"),
]


def project_claude_agent_hooks(
    config: ClaudeTargetConfig,
    *,
    bundle_name: KebabSlug | None,
    bundle_sha256: Sha256Hex | None,
    trust: OperatorTrustContext,
) -> ProjectedHooks | None:
    """Route Claude agent hooks exclusively through the unified project_hooks trust gate."""
    if isinstance(config, ClaudePluginConfig) or not config.hooks:
        return None
    if isinstance(config, ClaudeCliJsonConfig):
        scope: ProjectScope | UserScope | CliJsonScope = CliJsonScope(kind="cli_json")
    elif config.scope == "project":
        scope = ProjectScope(kind="project")
    else:
        scope = UserScope(kind="user")
    return project_hooks(
        config.hooks,
        bundle_name=bundle_name,
        bundle_sha256=bundle_sha256,
        profile=HARNESS_REGISTRY[HarnessId.CLAUDE],
        scope=scope,
        trust=trust,
    )


__all__ = [
    "AutoCompactWindow",
    "ClaudeCliJsonConfig",
    "ClaudeColor",
    "ClaudeExperimentalConfig",
    "ClaudePermissionMode",
    "ClaudePluginConfig",
    "ClaudeStandaloneConfig",
    "ClaudeTargetConfig",
    "EffortLevel",
    "PositiveTurns",
    "project_claude_agent_hooks",
]
