"""OpenAI Codex agent target config with discriminated CodexPermissionModel and unified MCP."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Literal, cast

from pydantic import Field, StrictBool, model_validator

from artagon_agent_gen.domain.base import FrozenBase
from artagon_agent_gen.domain.collections import PersistentMap, pmap_empty
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.hooks.models import OperatorTrustContext
from artagon_agent_gen.domain.mcp.policy import ActiveMcpServerKey
from artagon_agent_gen.domain.mcp.servers import (
    McpServerSpec,
    StdioMcpServer,
)
from artagon_agent_gen.domain.primitives import (
    LoopbackOrHttpsUrl,
    SafeRelPath,
    SingleLineDescription,
)
from artagon_agent_gen.domain.security.secrets import LiteralSecretValue

type CodexScope = Literal["plugin_staged", "project", "user"]
type CodexReasoningEffort = Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"]
type CodexSandboxMode = Literal["read-only", "workspace-write", "danger-full-access"]
type CodexApprovalPolicy = Literal["untrusted", "on-failure", "on-request", "never"]
type CodexWebSearchMode = Literal["disabled", "cached", "live", "indexed"]


class CodexSandboxPermission(FrozenBase):
    """Explicit Codex sandbox_mode permission variant (zero default on kind tag)."""

    kind: Literal["sandbox"]
    sandbox_mode: CodexSandboxMode
    approval_policy: CodexApprovalPolicy | None = None


class CodexDefaultPermissions(FrozenBase):
    """Explicit Codex default_permissions profile variant (zero default on kind tag)."""

    kind: Literal["default_permissions"]
    approval_policy: CodexApprovalPolicy | None = None
    writable_roots: tuple[SafeRelPath, ...] = ()
    network_access: StrictBool = False


class CodexInheritParentPermission(FrozenBase):
    """Subagent inherits parent Codex session sandbox and approvals (no kind default)."""

    kind: Literal["inherit_parent"]


type CodexPermissionModel = Annotated[
    CodexSandboxPermission | CodexDefaultPermissions | CodexInheritParentPermission,
    Field(discriminator="kind"),
]


class CodexFeaturesConfig(FrozenBase):
    """Codex child capability restriction flags."""

    shell_tool: StrictBool | None = None
    apps: StrictBool | None = None
    plugins: StrictBool | None = None
    memories: StrictBool | None = None
    request_permissions_tool: StrictBool | None = None


class OpenAiSkillToolDep(FrozenBase):
    """MCP dependency declaration inside Codex skills/*/agents/openai.yaml."""

    type: Literal["mcp"] = "mcp"
    value: SingleLineDescription
    description: SingleLineDescription | None = None
    transport: Literal["streamable_http", "stdio"] | None = None
    url: LoopbackOrHttpsUrl | None = None


class OpenAiSkillSidecar(FrozenBase):
    """Codex skills/*/agents/openai.yaml metadata sidecar."""

    display_name: SingleLineDescription | None = None
    short_description: SingleLineDescription | None = None
    default_prompt: SingleLineDescription | None = None
    allow_implicit_invocation: StrictBool = True
    tool_dependencies: tuple[OpenAiSkillToolDep, ...] = ()


def _empty_codex_mcp_map() -> PersistentMap[ActiveMcpServerKey, McpServerSpec]:
    return pmap_empty()


def _server_has_literal_secret(server: McpServerSpec) -> bool:
    if isinstance(server, StdioMcpServer):
        return any(isinstance(val, LiteralSecretValue) for val in server.env.values())
    return any(isinstance(val, LiteralSecretValue) for val in server.headers.values())


def _validate_codex_mcp_servers(
    scope: CodexScope,
    mcp_servers: Mapping[ActiveMcpServerKey, McpServerSpec],
) -> None:
    if scope == "plugin_staged" and mcp_servers:
        raise ValueError("Codex portable plugin_staged scope forbids mcp_servers")
    for server in mcp_servers.values():
        if server.transport == "sse":
            raise ValueError("Codex MCP servers support stdio and http transports only")
        if scope == "project" and _server_has_literal_secret(server):
            raise ValueError("Codex project scope forbids LiteralSecretValue in mcp_servers")


class CodexTargetConfig(FrozenBase):
    """OpenAI Codex standalone TOML agent configuration reusing unified McpServerSpec."""

    scope: CodexScope = "plugin_staged"
    model: SingleLineDescription | None = None
    model_reasoning_effort: CodexReasoningEffort | None = None
    model_reasoning_summary: Literal["auto", "concise", "detailed", "none"] | None = None
    model_verbosity: Literal["low", "medium", "high"] | None = None
    service_tier: Literal["flex", "fast", "standard", "default"] | None = None
    permissions: CodexPermissionModel | None = None
    nickname_candidates: tuple[SingleLineDescription, ...] = ()
    web_search: CodexWebSearchMode | None = None
    features: CodexFeaturesConfig | None = None
    mcp_servers: PersistentMap[ActiveMcpServerKey, McpServerSpec] = Field(
        default_factory=_empty_codex_mcp_map
    )
    emit_skill_sidecar: StrictBool = False
    skill_sidecar_path: SafeRelPath | None = None
    skill_sidecar: OpenAiSkillSidecar | None = None
    description_override: SingleLineDescription | None = None
    output_path: SafeRelPath | None = None

    @model_validator(mode="before")
    @classmethod
    def _reject_tools_key(cls, data: object) -> object:
        if isinstance(data, Mapping):
            raw = cast("Mapping[object, object]", data)
            if "tools" in raw:
                raise ValueError(
                    "Codex forbids per-role tools allowlist; use capabilities/permissions"
                )
            return raw
        return data

    @model_validator(mode="after")
    def _validate_codex_invariants(self) -> CodexTargetConfig:
        if self.scope == "plugin_staged" and self.model is not None:
            raise ValueError("Codex portable plugin_staged scope forbids hardcoded model")
        _validate_codex_mcp_servers(self.scope, self.mcp_servers)
        if self.emit_skill_sidecar and self.skill_sidecar is None:
            raise ValueError("Codex emit_skill_sidecar=True requires skill_sidecar metadata")
        return self


def validate_codex_stdio_mcp_trust(
    config: CodexTargetConfig,
    *,
    trust: OperatorTrustContext,
) -> None:
    """Enforce operator trust gate before emitting project-scope Codex stdio MCP servers."""
    if config.scope != "project":
        return
    has_stdio = any(isinstance(srv, StdioMcpServer) for srv in config.mcp_servers.values())
    if has_stdio and not trust.is_project_stdio_mcp_authorized():
        raise DomainError(
            "Project-scope Codex stdio MCP requires --allow-project-stdio-mcp",
            exit_code=ExitCode.TRUST_DENIED,
            reason_code=ReasonCode.STDIO_MCP_TRUST_REQUIRED,
        )


__all__ = [
    "CodexApprovalPolicy",
    "CodexDefaultPermissions",
    "CodexFeaturesConfig",
    "CodexInheritParentPermission",
    "CodexPermissionModel",
    "CodexReasoningEffort",
    "CodexSandboxMode",
    "CodexSandboxPermission",
    "CodexScope",
    "CodexTargetConfig",
    "CodexWebSearchMode",
    "OpenAiSkillSidecar",
    "OpenAiSkillToolDep",
    "validate_codex_stdio_mcp_trust",
]
