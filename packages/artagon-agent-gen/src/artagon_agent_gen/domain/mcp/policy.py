"""Pure MCP policy, access mode, preset, and provider override domain models."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import Annotated, Final, cast

from pydantic import AfterValidator, Field, StrictBool, field_validator

from artagon_agent_gen.domain.base import FrozenBase
from artagon_agent_gen.domain.collections import PersistentMap, pmap_empty
from artagon_agent_gen.domain.harnesses.ids import HarnessId, McpTargetId, parse_mcp_target_id
from artagon_agent_gen.domain.mcp.fleet import DEFAULT_MCP_FLEET_POLICY, McpFleetPolicy
from artagon_agent_gen.domain.primitives import McpServerKey, McpToolPattern

# Backward-compatible names derived from the data-driven default fleet policy.
MCP_PROJECT_ONLY_SERVERS: Final[frozenset[str]] = DEFAULT_MCP_FLEET_POLICY.project_only_names()
MCP_CLI_DOCS_ALIAS: Final[str] = "cli-docs"
MCP_CLI_DOCS_SERVERS: Final[tuple[str, ...]] = DEFAULT_MCP_FLEET_POLICY.expand_aliases(
    (MCP_CLI_DOCS_ALIAS,)
)
DISABLED_RESEARCH_MCP_SERVERS: Final[frozenset[str]] = DEFAULT_MCP_FLEET_POLICY.disabled_names()


def _reject_disabled_research_server(value: McpServerKey) -> McpServerKey:
    if str(value) in DISABLED_RESEARCH_MCP_SERVERS:
        raise ValueError("MCP server is disabled by fleet policy")
    return value


type ActiveMcpServerKey = Annotated[
    McpServerKey,
    AfterValidator(_reject_disabled_research_server),
]


class McpAccessMode(StrEnum):
    """Canonical MCP permission mode for defaults, presets, and server overrides."""

    DENY = "deny"
    ASK = "ask"
    READ_ONLY = "read-only"
    FULL = "full"


class McpPolicyPreset(StrEnum):
    """Built-in MCP permission presets matching configs/mcp-tool-groups.json."""

    STRICT = "strict"
    READ_ONLY = "read-only"
    DEVELOPER = "developer"
    RESEARCH = "research"
    AUTONOMOUS = "autonomous"


class McpGatewayTransport(StrEnum):
    """Client transport mode for AgentGateway routes."""

    STDIO = "stdio"
    HTTP = "http"


class McpServerPolicy(FrozenBase):
    """Per-server permission mode and explicit allow/ask/deny tool overrides."""

    mode: McpAccessMode | None = None
    allow: tuple[McpToolPattern, ...] = ()
    ask: tuple[McpToolPattern, ...] = ()
    deny: tuple[McpToolPattern, ...] = ()


type McpServerPolicyEntry = McpAccessMode | McpServerPolicy


def _empty_server_policy_map() -> PersistentMap[ActiveMcpServerKey, McpServerPolicyEntry]:
    return pmap_empty()


def _empty_provider_override_map() -> PersistentMap[McpTargetId, McpProviderPolicyOverride]:
    return pmap_empty()


class McpProviderPolicyOverride(FrozenBase):
    """Per-provider permission override scope (no nested providers)."""

    default: McpAccessMode | None = None
    servers: PersistentMap[ActiveMcpServerKey, McpServerPolicyEntry] = Field(
        default_factory=_empty_server_policy_map
    )


def _normalize_provider_key(raw: object) -> McpTargetId:
    if isinstance(raw, HarnessId):
        return parse_mcp_target_id(raw)
    if isinstance(raw, str):
        return parse_mcp_target_id(raw)
    raise ValueError("Provider key must be a string")


def _normalize_provider_mapping(value: object) -> object:
    if not isinstance(value, Mapping):
        return value
    raw = cast("Mapping[object, object]", value)
    normalized: dict[McpTargetId, object] = {}
    for key, item in raw.items():
        provider = _normalize_provider_key(key)
        if provider in normalized:
            raise ValueError("Duplicate MCP provider override")
        normalized[provider] = item
    return normalized


class McpPermissionsSpec(FrozenBase):
    """Top-level `permissions` block inside an MCP policy file."""

    default: McpAccessMode | None = None
    servers: PersistentMap[ActiveMcpServerKey, McpServerPolicyEntry] = Field(
        default_factory=_empty_server_policy_map
    )
    providers: PersistentMap[McpTargetId, McpProviderPolicyOverride] = Field(
        default_factory=_empty_provider_override_map
    )

    @field_validator("providers", mode="before")
    @classmethod
    def _validate_provider_keys(cls, value: object) -> object:
        return _normalize_provider_mapping(value)


def expand_server_aliases(
    names: Sequence[str], fleet: McpFleetPolicy = DEFAULT_MCP_FLEET_POLICY
) -> tuple[str, ...]:
    """Expand server group aliases (cli-docs) preserving first-seen deterministic order."""
    return fleet.expand_aliases(names)


def _normalize_agent_list(value: object) -> object:
    if not isinstance(value, (list, tuple)):
        return value
    seq = cast("Sequence[object]", value)
    normalized: list[McpTargetId] = []
    for item in seq:
        provider = _normalize_provider_key(item)
        if provider not in normalized:
            normalized.append(provider)
    return tuple(normalized)


class McpPolicySpec(FrozenBase):
    """Canonical `.mcp-policy.json` / `mcp-global-policy.json` policy schema."""

    include: tuple[ActiveMcpServerKey, ...] = ()
    exclude: tuple[McpServerKey, ...] = ()
    agents: tuple[McpTargetId, ...] = ()
    portable: StrictBool | None = None
    gateway_transport: McpGatewayTransport | None = None
    preset: McpPolicyPreset | None = None
    permissions: McpPermissionsSpec | None = None

    @field_validator("agents", mode="before")
    @classmethod
    def _validate_agents(cls, value: object) -> object:
        return _normalize_agent_list(value)

    def has_permissions_config(self) -> bool:
        """Return True when the policy declares a preset or explicit permissions block."""
        return self.preset is not None or self.permissions is not None

    def expanded_include(self, fleet: McpFleetPolicy = DEFAULT_MCP_FLEET_POLICY) -> tuple[str, ...]:
        """Return include server names with group aliases expanded."""
        return fleet.expand_aliases(tuple(str(name) for name in self.include))

    def expanded_exclude(self, fleet: McpFleetPolicy = DEFAULT_MCP_FLEET_POLICY) -> tuple[str, ...]:
        """Return deterministically sorted excluded server names with aliases expanded."""
        return tuple(sorted(set(fleet.expand_aliases(tuple(str(name) for name in self.exclude)))))


def collect_policy_permission_servers(policy: McpPolicySpec) -> tuple[str, ...]:
    """Collect sorted server names referenced in policy.permissions and provider overrides."""
    if policy.permissions is None:
        return ()
    names: set[str] = {str(key) for key in policy.permissions.servers}
    for prov_override in policy.permissions.providers.values():
        names.update(str(key) for key in prov_override.servers)
    return tuple(sorted(names))


__all__ = [
    "DISABLED_RESEARCH_MCP_SERVERS",
    "MCP_CLI_DOCS_ALIAS",
    "MCP_CLI_DOCS_SERVERS",
    "MCP_PROJECT_ONLY_SERVERS",
    "ActiveMcpServerKey",
    "McpAccessMode",
    "McpGatewayTransport",
    "McpPermissionsSpec",
    "McpPolicyPreset",
    "McpPolicySpec",
    "McpProviderPolicyOverride",
    "McpServerPolicy",
    "McpServerPolicyEntry",
    "collect_policy_permission_servers",
    "expand_server_aliases",
]
