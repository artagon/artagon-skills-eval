"""Unified McpBundleSpec enforcing scope secret hygiene and project-only server boundaries."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Annotated, Final, Literal, cast

from pydantic import BeforeValidator, Field, StrictBool, field_validator, model_validator

from artagon_agent_gen.domain.base import FrozenBase, _reject_bool
from artagon_agent_gen.domain.collections import PersistentMap, pmap_empty, pmap_from
from artagon_agent_gen.domain.config.scope import ProjectScope, UserScope
from artagon_agent_gen.domain.harnesses.ids import (
    ACTIVE_MCP_TARGETS,
    HarnessId,
    McpTargetId,
    parse_mcp_target_id,
)
from artagon_agent_gen.domain.mcp.policy import (
    MCP_PROJECT_ONLY_SERVERS,
    ActiveMcpServerKey,
    McpPolicySpec,
    collect_policy_permission_servers,
)
from artagon_agent_gen.domain.mcp.servers import (
    McpServerSpec,
    StdioMcpServer,
)
from artagon_agent_gen.domain.security.redaction import is_sensitive_key, redact_args
from artagon_agent_gen.domain.security.secrets import LiteralSecretValue, McpSecretOrRef
from artagon_agent_gen.shims.constants import SECRET_ARG_FLAG_RE, SECRET_VALUE_PATTERNS

type McpBundleSchemaVersion = Annotated[
    Literal[1, "mcp-sync/v1"],
    BeforeValidator(_reject_bool),
]

type McpBundleScope = Annotated[
    ProjectScope | UserScope,
    Field(discriminator="kind"),
]

_SECRET_QUERY_KEY_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:\A|[_-])(?:key|auth|sig|signature|jwt|session)(?:\Z|[_-])",
    re.IGNORECASE,
)


def _default_user_scope() -> UserScope:
    return UserScope(kind="user")


def _parse_provider_entry(item: object) -> McpTargetId:
    if isinstance(item, (HarnessId, str)):
        return parse_mcp_target_id(item)
    raise ValueError("Provider entry must be a string")


def _normalize_providers(value: object) -> object:
    if not isinstance(value, (list, tuple)):
        return value
    seq = cast("Sequence[object]", value)
    out: list[McpTargetId] = []
    for item in seq:
        prov = _parse_provider_entry(item)
        if prov in out:
            raise ValueError("Duplicate MCP provider in bundle")
        out.append(prov)
    return tuple(out)


def _empty_servers_map() -> PersistentMap[ActiveMcpServerKey, McpServerSpec]:
    return pmap_empty()


def _has_literal_secret[K](mapping: Mapping[K, McpSecretOrRef]) -> bool:
    return any(isinstance(val, LiteralSecretValue) for val in mapping.values())


def _server_has_literal_secret(server: McpServerSpec) -> bool:
    if isinstance(server, StdioMcpServer):
        return _has_literal_secret(server.env)
    return _has_literal_secret(server.headers)


def _arg_has_secret_risk(args: Sequence[str]) -> bool:
    if not args:
        return False
    if tuple(args) != redact_args(args):
        return True
    return any(SECRET_ARG_FLAG_RE.match(arg) is not None for arg in args)


def _query_param_is_secret(part: str) -> bool:
    key, _, raw_val = part.partition("=")
    if key and (is_sensitive_key(key) or _SECRET_QUERY_KEY_RE.search(key) is not None):
        return True
    return any(pat.search(raw_val) is not None for pat in SECRET_VALUE_PATTERNS)


def _url_has_secret_query(url: str) -> bool:
    if "?" not in url:
        return False
    query = url.split("?", 1)[1]
    return any(_query_param_is_secret(part) for part in query.split("&") if part)


def _validate_user_scope_servers(server_names: Sequence[str]) -> None:
    if any(name in MCP_PROJECT_ONLY_SERVERS for name in server_names):
        raise ValueError("Project-only MCP servers are forbidden in user scope")


def _validate_project_server_hygiene(server: McpServerSpec) -> None:
    if _server_has_literal_secret(server):
        raise ValueError("LiteralSecretValue is forbidden in project scope")
    if isinstance(server, StdioMcpServer):
        if _arg_has_secret_risk(tuple(str(arg) for arg in server.args)):
            raise ValueError("Secret-like CLI arguments are forbidden in project scope")
        return
    if _url_has_secret_query(server.url):
        raise ValueError("Secret-like URL query parameters are forbidden in project scope")


class McpBundleSpec(FrozenBase):
    """Unified v2 MCP declaration and policy bundle with scope-enforced secret hygiene."""

    schema_version: McpBundleSchemaVersion = "mcp-sync/v1"
    scope: McpBundleScope = Field(default_factory=_default_user_scope)
    providers: tuple[McpTargetId, ...] = ACTIVE_MCP_TARGETS
    servers: PersistentMap[ActiveMcpServerKey, McpServerSpec] = Field(
        default_factory=_empty_servers_map
    )
    policy: McpPolicySpec = Field(default_factory=McpPolicySpec)
    allow_literal_secrets: StrictBool = False

    @field_validator("providers", mode="before")
    @classmethod
    def _validate_providers(cls, value: object) -> object:
        return _normalize_providers(value)

    @model_validator(mode="after")
    def _validate_bundle_invariants(self) -> McpBundleSpec:
        if not self.providers:
            raise ValueError("McpBundleSpec requires at least one provider")
        if isinstance(self.scope, ProjectScope):
            for server in self.servers.values():
                _validate_project_server_hygiene(server)
            return self
        _validate_user_scope_servers(tuple(str(k) for k in self.servers))
        _validate_user_scope_servers(self.policy.expanded_include())
        _validate_user_scope_servers(collect_policy_permission_servers(self.policy))
        if not self.allow_literal_secrets and any(
            _server_has_literal_secret(srv) for srv in self.servers.values()
        ):
            raise ValueError("LiteralSecretValue requires allow_literal_secrets=True in user scope")
        return self

    def effective_providers(
        self,
        cli_providers: tuple[McpTargetId, ...] | None = None,
    ) -> tuple[McpTargetId, ...]:
        """Resolve effective provider tuple: CLI > policy.agents > bundle.providers."""
        if cli_providers:
            return cli_providers
        if self.policy.agents:
            return self.policy.agents
        return self.providers

    def effective_server_names(self) -> tuple[ActiveMcpServerKey, ...]:
        """Return deterministically sorted active server keys after policy include/exclude."""
        excluded = set(self.policy.expanded_exclude())
        included = self.policy.expanded_include()
        allowed = set(included) if included else None
        return tuple(
            key
            for key in sorted(self.servers, key=str)
            if str(key) not in excluded and (allowed is None or str(key) in allowed)
        )

    def effective_servers(self) -> PersistentMap[ActiveMcpServerKey, McpServerSpec]:
        """Return persistent map of declared servers filtered by policy include/exclude."""
        return pmap_from([(key, self.servers[key]) for key in self.effective_server_names()])

    def has_stdio_servers(self) -> bool:
        """Return True when any effective server uses local stdio command execution."""
        return any(
            isinstance(server, StdioMcpServer) for server in self.effective_servers().values()
        )


__all__ = [
    "McpBundleSchemaVersion",
    "McpBundleScope",
    "McpBundleSpec",
]
