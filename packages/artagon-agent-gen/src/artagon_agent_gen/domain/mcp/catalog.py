"""100% pure MCP tool-groups catalog data models (file loading lives in shell/loaders/)."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BeforeValidator, Field, model_validator

from artagon_agent_gen.domain.base import FrozenBase, _reject_bool
from artagon_agent_gen.domain.collections import PersistentMap, pmap_empty
from artagon_agent_gen.domain.mcp.fleet import McpFleetPolicy, McpWorkspaceMarker
from artagon_agent_gen.domain.mcp.policy import McpAccessMode, McpPolicyPreset
from artagon_agent_gen.domain.primitives import (
    McpServerKey,
    McpToolPattern,
    RawMcpServerKey,
    SingleLineDescription,
)


def _check_unique_tools(tools: tuple[McpToolPattern, ...]) -> None:
    if len(set(tools)) != len(tools):
        raise ValueError("Tool group contains duplicate tool entries")


class McpToolGroupEntry(FrozenBase):
    """Read, write, and never-allow tool classification for one MCP server."""

    read: tuple[McpToolPattern, ...] = ()
    write: tuple[McpToolPattern, ...] = ()
    never: tuple[McpToolPattern, ...] = ()

    @model_validator(mode="after")
    def _validate_disjoint_groups(self) -> McpToolGroupEntry:
        _check_unique_tools(self.read)
        _check_unique_tools(self.write)
        _check_unique_tools(self.never)
        read_set, write_set, never_set = set(self.read), set(self.write), set(self.never)
        if (read_set & write_set) or (read_set & never_set) or (write_set & never_set):
            raise ValueError("Tool group read, write, and never lists must be disjoint")
        return self


def _empty_preset_servers() -> PersistentMap[McpServerKey, McpAccessMode]:
    return pmap_empty()


class McpPresetDefinition(FrozenBase):
    """Named permission preset mapping a default access mode and server mode overrides."""

    description: SingleLineDescription | None = None
    default: McpAccessMode
    servers: PersistentMap[McpServerKey, McpAccessMode] = Field(
        default_factory=_empty_preset_servers
    )


class McpToolGroupsCatalog(FrozenBase):
    """Strict pure model for canonical configs/mcp-tool-groups.json."""

    schema_version: Annotated[Literal[1], BeforeValidator(_reject_bool)] = 1
    presets: PersistentMap[McpPolicyPreset, McpPresetDefinition]
    servers: PersistentMap[McpServerKey, McpToolGroupEntry]
    fleet_policy: McpFleetPolicy = Field(default_factory=McpFleetPolicy)

    @model_validator(mode="after")
    def _validate_non_empty_presets(self) -> McpToolGroupsCatalog:
        if not self.presets:
            raise ValueError("McpToolGroupsCatalog requires at least one preset")
        return self

    def lookup_server(self, server_name: str) -> tuple[bool, McpToolGroupEntry]:
        """Look up a server's tool groups, including deep-research-* alias fallback."""
        key = RawMcpServerKey(server_name)
        if key in self.servers:
            return True, self.servers[key]
        fallback = RawMcpServerKey("deep-research-mcp")
        if server_name.startswith("deep-research-") and fallback in self.servers:
            return True, self.servers[fallback]
        return False, McpToolGroupEntry()


__all__ = [
    "McpFleetPolicy",
    "McpPresetDefinition",
    "McpToolGroupEntry",
    "McpToolGroupsCatalog",
    "McpWorkspaceMarker",
]
