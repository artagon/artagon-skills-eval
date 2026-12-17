"""CAO v2.5.4 profile target configuration reusing unified McpServerSpec."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Annotated, Final, Literal, cast

from pydantic import (
    AfterValidator,
    BeforeValidator,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    model_validator,
)

from artagon_agent_gen.domain.agents.targets._cao_validators import (
    CAO_HEADER_CAPABLE_PROVIDERS,
    CAO_HTTP_MCP_PROVIDERS,
    CAO_PROMPT_ONLY_PROVIDERS,
    CAO_SSE_MCP_PROVIDERS,
    CaoCodexScalar,
    CaoPermissionMode,
    CaoProvider,
    validate_cao_codex_config,
    validate_cao_mcp_server,
)
from artagon_agent_gen.domain.base import FrozenBase, _reject_bool
from artagon_agent_gen.domain.collections import PersistentMap, pmap_empty
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.hooks.models import OperatorTrustContext
from artagon_agent_gen.domain.mcp.policy import ActiveMcpServerKey
from artagon_agent_gen.domain.mcp.servers import McpServerSpec, StdioMcpServer
from artagon_agent_gen.domain.primitives import (
    KebabSlug,
    NonEmptyPrompt,
    PositiveInt,
    SafeRelPath,
    SingleLineDescription,
)

type CaoRole = Literal["supervisor", "developer", "reviewer", "workflow_scout"]
type CaoClaudeEffort = Literal["low", "medium", "high", "xhigh"]
type CaoSwarmConcurrency = Annotated[StrictInt, BeforeValidator(_reject_bool), Field(ge=1, le=10)]

_CAO_NAME_SCHEMA_PATTERN: Final[str] = r"^[A-Za-z0-9_-]{1,64}$"
_CAO_EPHEMERAL_RE: Final[re.Pattern[str]] = re.compile(
    r"\A[A-Z][A-Za-z0-9]{1,23}-[a-z][a-z0-9_]{2,31}-[0-9a-f]{4}\Z"
)
_KIRO_EFFORT_SCHEMA_PATTERN: Final[str] = r"^[a-z][a-z0-9_-]{0,31}$"


def _reject_ephemeral_cao_name(value: str) -> str:
    if _CAO_EPHEMERAL_RE.fullmatch(value) is not None:
        raise ValueError("CAO profile name collides with reserved ephemeral name pattern")
    return value


type CaoProfileName = Annotated[
    StrictStr,
    Field(min_length=1, max_length=64, pattern=_CAO_NAME_SCHEMA_PATTERN),
    AfterValidator(_reject_ephemeral_cao_name),
]


class CaoClaudeConfig(FrozenBase):
    """CAO claudeConfig block (CLI ladder excludes API-only 'max')."""

    effort: CaoClaudeEffort | None = None
    fallback_model: Annotated[StrictStr, Field(min_length=1, max_length=128)] | None = None


class CaoKiroConfig(FrozenBase):
    """CAO Kiro v3 config block."""

    effort: Annotated[StrictStr, Field(pattern=_KIRO_EFFORT_SCHEMA_PATTERN)] | None = None


class CaoPathMap(FrozenBase):
    """Host-to-guest container path rewrite rule."""

    host: SingleLineDescription
    guest: SingleLineDescription


class CaoContainerConfig(FrozenBase):
    """CAO container path_maps configuration."""

    path_maps: tuple[CaoPathMap, ...] = ()


def _empty_cao_mcp_map() -> PersistentMap[ActiveMcpServerKey, McpServerSpec]:
    return pmap_empty()


def _empty_codex_config() -> PersistentMap[StrictStr, CaoCodexScalar]:
    return pmap_empty()


class CaoProfileConfig(FrozenBase):
    """CAO v2.5.4 Markdown profile configuration reusing unified McpServerSpec."""

    name_override: CaoProfileName | None = None
    provider: CaoProvider = "claude_code"
    role: CaoRole = "developer"
    model: Annotated[StrictStr, Field(min_length=1, max_length=128)] | None = None
    permission_mode: CaoPermissionMode | None = Field(default=None, alias="permissionMode")
    allowed_tools_extra: tuple[SingleLineDescription, ...] = ()
    delegate_tools: tuple[SingleLineDescription, ...] | None = Field(
        default=None,
        alias="delegateTools",
    )
    skills: tuple[KebabSlug, ...] | None = None
    capabilities: tuple[Annotated[StrictStr, Field(min_length=1, max_length=128)], ...] = Field(
        default=(),
        max_length=32,
    )
    tags: tuple[CaoProfileName, ...] = Field(default=(), max_length=32)
    mcp_servers: PersistentMap[ActiveMcpServerKey, McpServerSpec] = Field(
        default_factory=_empty_cao_mcp_map,
        alias="mcpServers",
    )
    claude_config: CaoClaudeConfig | None = Field(default=None, alias="claudeConfig")
    native_agent: SingleLineDescription | None = None
    codex_profile: SingleLineDescription | None = Field(default=None, alias="codexProfile")
    codex_config: PersistentMap[StrictStr, CaoCodexScalar] = Field(
        default_factory=_empty_codex_config,
        alias="codexConfig",
    )
    engine: Literal["v2", "v3", "kas"] | None = None
    kiro_config: CaoKiroConfig | None = Field(default=None, alias="kiroConfig")
    kimi_swarm: StrictBool | None = Field(default=None, alias="kimiSwarm")
    kimi_swarm_max_concurrency: CaoSwarmConcurrency | None = Field(
        default=None,
        alias="kimiSwarmMaxConcurrency",
    )
    hermes_profile: SingleLineDescription | None = Field(default=None, alias="hermesProfile")
    grok_native_workflows: StrictBool | None = Field(default=None, alias="grokNativeWorkflows")
    provider_init_timeout: PositiveInt | None = None
    container: CaoContainerConfig | None = None
    transport_appendix: NonEmptyPrompt | None = None
    emit_compensating_prose: StrictBool = True
    description_override: SingleLineDescription | None = None
    output_path: SafeRelPath | None = None

    @model_validator(mode="before")
    @classmethod
    def _reject_forbidden_cao_keys(cls, data: object) -> object:
        if isinstance(data, Mapping):
            raw = cast("Mapping[object, object]", data)
            if "autoApproveTools" in raw:
                raise ValueError("CAO autoApproveTools is deprecated and forbidden")
            if "x-cao-source-stem" in raw:
                raise ValueError("CAO x-cao-source-stem is generated provenance only")
            return raw
        return data

    @model_validator(mode="after")
    def _validate_cao_invariants(self) -> CaoProfileConfig:
        validate_cao_codex_config(self.codex_config, self.permission_mode)
        for srv in self.mcp_servers.values():
            validate_cao_mcp_server(self.provider, srv)
        return self


def validate_cao_stdio_mcp_trust(
    config: CaoProfileConfig,
    *,
    trust: OperatorTrustContext,
) -> None:
    """Enforce operator trust gate before emitting project-scope CAO stdio MCP servers."""
    has_stdio = any(isinstance(srv, StdioMcpServer) for srv in config.mcp_servers.values())
    if has_stdio and not trust.is_project_stdio_mcp_authorized():
        raise DomainError(
            "CAO stdio MCP servers require --allow-project-stdio-mcp operator consent",
            exit_code=ExitCode.TRUST_DENIED,
            reason_code=ReasonCode.STDIO_MCP_TRUST_REQUIRED,
        )


__all__ = [
    "CAO_HEADER_CAPABLE_PROVIDERS",
    "CAO_HTTP_MCP_PROVIDERS",
    "CAO_PROMPT_ONLY_PROVIDERS",
    "CAO_SSE_MCP_PROVIDERS",
    "CaoClaudeConfig",
    "CaoClaudeEffort",
    "CaoCodexScalar",
    "CaoContainerConfig",
    "CaoKiroConfig",
    "CaoPathMap",
    "CaoPermissionMode",
    "CaoProfileConfig",
    "CaoProfileName",
    "CaoProvider",
    "CaoRole",
    "CaoSwarmConcurrency",
    "validate_cao_stdio_mcp_trust",
]
