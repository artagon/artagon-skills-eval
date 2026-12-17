"""GitHub Copilot .agent.md target configuration reusing unified McpServerSpec."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Literal, cast

from pydantic import BeforeValidator, Field, StrictBool, StrictInt, StrictStr, model_validator

from artagon_agent_gen.domain.base import FrozenBase, _reject_bool
from artagon_agent_gen.domain.collections import PersistentMap, pmap_empty
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.hooks.models import OperatorTrustContext
from artagon_agent_gen.domain.mcp.policy import ActiveMcpServerKey
from artagon_agent_gen.domain.mcp.servers import McpServerSpec, StdioMcpServer
from artagon_agent_gen.domain.primitives import (
    NonEmptyPrompt,
    SafeRelPath,
    SafeText,
    SingleLineDescription,
)
from artagon_agent_gen.domain.security.secrets import LiteralSecretValue

type CopilotScope = Literal["plugin", "project", "user"]
type CopilotBodyCharCap = Annotated[
    StrictInt,
    BeforeValidator(_reject_bool),
    Field(ge=1, le=30_000),
]


class CopilotHandoff(FrozenBase):
    """VS Code / Copilot handoff transition descriptor."""

    label: SingleLineDescription
    agent: SingleLineDescription
    prompt: NonEmptyPrompt
    send: StrictBool = False
    model: SingleLineDescription | None = None


def _empty_str_map() -> PersistentMap[StrictStr, SafeText]:
    return pmap_empty()


def _empty_copilot_mcp_map() -> PersistentMap[ActiveMcpServerKey, McpServerSpec]:
    return pmap_empty()


def _server_has_literal_secret(server: McpServerSpec) -> bool:
    if isinstance(server, StdioMcpServer):
        return any(isinstance(val, LiteralSecretValue) for val in server.env.values())
    return any(isinstance(val, LiteralSecretValue) for val in server.headers.values())


class CopilotTargetConfig(FrozenBase):
    """GitHub Copilot .agent.md configuration (<= 30,000 char body cap)."""

    scope: CopilotScope = "plugin"
    target: Literal["vscode", "github-copilot"] | None = None
    model: SingleLineDescription | None = None
    disable_model_invocation: StrictBool = Field(
        default=False,
        alias="disable-model-invocation",
    )
    user_invocable: StrictBool = Field(default=True, alias="user-invocable")
    agents: tuple[SingleLineDescription, ...] | None = None
    handoffs: tuple[CopilotHandoff, ...] = ()
    argument_hint: SingleLineDescription | None = Field(default=None, alias="argument-hint")
    metadata: PersistentMap[StrictStr, SafeText] = Field(default_factory=_empty_str_map)
    mcp_servers: PersistentMap[ActiveMcpServerKey, McpServerSpec] = Field(
        default_factory=_empty_copilot_mcp_map,
        alias="mcp-servers",
    )
    max_body_chars: CopilotBodyCharCap = 30_000
    description_override: SingleLineDescription | None = None
    output_path: SafeRelPath | None = None

    @model_validator(mode="before")
    @classmethod
    def _reject_deprecated_infer(cls, data: object) -> object:
        if isinstance(data, Mapping):
            raw = cast("Mapping[object, object]", data)
            if "infer" in raw:
                raise ValueError(
                    "Copilot infer field is deprecated; use disable-model-invocation and user-invocable"
                )
            return raw
        return data

    @model_validator(mode="after")
    def _validate_scope_mcp(self) -> CopilotTargetConfig:
        if self.scope == "plugin" and self.mcp_servers:
            raise ValueError("Copilot plugin-scoped agents forbid mcp-servers")
        if self.scope == "project" and any(
            _server_has_literal_secret(srv) for srv in self.mcp_servers.values()
        ):
            raise ValueError("Copilot project-scoped agents forbid LiteralSecretValue")
        return self


def validate_copilot_stdio_mcp_trust(
    config: CopilotTargetConfig,
    *,
    trust: OperatorTrustContext,
) -> None:
    """Enforce operator trust gate before emitting project-scope Copilot stdio MCP servers."""
    if config.scope != "project":
        return
    has_stdio = any(isinstance(srv, StdioMcpServer) for srv in config.mcp_servers.values())
    if has_stdio and not trust.is_project_stdio_mcp_authorized():
        raise DomainError(
            "Project-scope Copilot stdio MCP requires --allow-project-stdio-mcp",
            exit_code=ExitCode.TRUST_DENIED,
            reason_code=ReasonCode.STDIO_MCP_TRUST_REQUIRED,
        )


__all__ = [
    "CopilotBodyCharCap",
    "CopilotHandoff",
    "CopilotScope",
    "CopilotTargetConfig",
    "validate_copilot_stdio_mcp_trust",
]
