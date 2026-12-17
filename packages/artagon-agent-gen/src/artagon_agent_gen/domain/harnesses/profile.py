"""VersionPin, ScopePaths, and composed frozen HarnessProfile ADT."""

from __future__ import annotations

from typing import Annotated

from pydantic import Field, StrictBool, StrictStr, model_validator

from artagon_agent_gen.domain.base import FrozenModel
from artagon_agent_gen.domain.collections import (
    PersistentMap,
    SortedUniqueStrTuple,
    pmap_empty,
)
from artagon_agent_gen.domain.harnesses.capabilities import (
    AgentCapabilities,
    ArtifactSurface,
    CommandCapabilities,
    HookCapabilities,
    JsonMcpCaps,
    McpCapabilities,
    McpWireCompatMode,
    PluginCapabilities,
    ProvenanceKind,
    RuleCapabilities,
    SkillCapabilities,
    TomlMcpCaps,
    UnsupportedMcpCaps,
    YamlInlineMcpCaps,
)
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.primitives import (
    EnvVarName,
    OsPlatform,
    PathTemplate,
    SafeRelPath,
    SingleLineDescription,
)


def _empty_admin_paths() -> PersistentMap[OsPlatform, tuple[StrictStr, ...]]:
    return pmap_empty()


def _empty_surface_paths() -> PersistentMap[ArtifactSurface, ScopePaths]:
    return pmap_empty()


class VersionPin(FrozenModel):
    """Pinned upstream schema/runtime version metadata and MCP wire-key pin."""

    schema_baseline_version: StrictStr | None = None
    runtime_verified_version: StrictStr | None = None
    pinned_date: Annotated[StrictStr, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")] | None = None
    provenance: ProvenanceKind
    vendored_schema_ids: SortedUniqueStrTuple = ()
    mcp_wire_compat: McpWireCompatMode = "url"
    drift_note: SingleLineDescription | None = None


class ScopePaths(FrozenModel):
    """Per-surface project, user, legacy user, admin paths, env overrides, and security flags."""

    project: tuple[SafeRelPath, ...] = ()
    user: tuple[PathTemplate, ...] = ()
    legacy_user: tuple[PathTemplate, ...] = ()
    admin: PersistentMap[OsPlatform, tuple[StrictStr, ...]] = Field(
        default_factory=_empty_admin_paths
    )
    env_overrides: tuple[EnvVarName, ...] = ()
    walks_to_repo_root: StrictBool = False
    trust_gated_project: StrictBool = False
    is_secret_bearing: StrictBool = False


class HarnessProfile(FrozenModel):
    """Single-source-of-truth immutable capability and path registry entry for one harness."""

    harness_id: HarnessId
    display_name: SingleLineDescription
    cli_aliases: SortedUniqueStrTuple = ()
    version_pin: VersionPin
    paths: PersistentMap[ArtifactSurface, ScopePaths] = Field(default_factory=_empty_surface_paths)
    skills: SkillCapabilities | None = None
    agents: AgentCapabilities
    commands: CommandCapabilities
    rules: RuleCapabilities
    hooks: HookCapabilities
    mcp: McpCapabilities
    plugins: PluginCapabilities

    @model_validator(mode="after")
    def _validate_wire_compat_alignment(self) -> HarnessProfile:
        match self.mcp:
            case JsonMcpCaps() | TomlMcpCaps() | YamlInlineMcpCaps():
                if self.mcp.remote_url_key != self.version_pin.mcp_wire_compat:
                    raise ValueError("MCP remote_url_key must match version_pin.mcp_wire_compat")
            case UnsupportedMcpCaps():
                pass
        return self

    def supports_surface(self, surface: ArtifactSurface) -> bool:
        """Return True when this harness natively supports the requested artifact surface."""
        checks: dict[ArtifactSurface, bool] = {
            "skills": self.skills is not None,
            "agents": self.agents.format != "unsupported",
            "commands": self.commands.supported,
            "rules": self.rules.supported,
            "hooks": self.hooks.kind != "unsupported",
            "mcp": self.mcp.kind != "unsupported",
            "plugins": self.plugins.supported,
            "settings": "settings" in self.paths,
        }
        return checks[surface]


__all__ = [
    "HarnessProfile",
    "ScopePaths",
    "VersionPin",
]
