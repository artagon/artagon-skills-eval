"""Pure data-driven MCP fleet policy carried by `McpToolGroupsCatalog.fleet_policy`."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from pydantic import Field, model_validator

from artagon_agent_gen.domain.base import FrozenBase
from artagon_agent_gen.domain.collections import PersistentMap, pmap_from
from artagon_agent_gen.domain.primitives import (
    McpServerKey,
    RawMcpServerKey,
    RawSafeRelPath,
    SafeRelPath,
)

_BASELINE_DISABLED: Final[tuple[McpServerKey, ...]] = (
    RawMcpServerKey("google-devknowledge"),
    RawMcpServerKey("gemini-search"),
)
_BASELINE_PROJECT_ONLY: Final[tuple[McpServerKey, ...]] = (
    RawMcpServerKey("serena"),
    RawMcpServerKey("idea"),
    RawMcpServerKey("ast-grep"),
)


def _rel(*paths: str) -> tuple[SafeRelPath, ...]:
    return tuple(RawSafeRelPath(p) for p in paths)


class McpWorkspaceMarker(FrozenBase):
    """Workspace marker rule: suggest `server` when any file or non-empty directory exists."""

    server: McpServerKey
    any_files: tuple[SafeRelPath, ...] = ()
    non_empty_dirs: tuple[SafeRelPath, ...] = ()

    @model_validator(mode="after")
    def _validate_has_probe(self) -> McpWorkspaceMarker:
        if not self.any_files and not self.non_empty_dirs:
            raise ValueError("Workspace marker requires at least one file or directory probe")
        return self


_BASELINE_MARKERS: Final[tuple[McpWorkspaceMarker, ...]] = (
    McpWorkspaceMarker(
        server=RawMcpServerKey("serena"),
        any_files=_rel(".serena/project.yml"),
        non_empty_dirs=_rel(".serena"),
    ),
    McpWorkspaceMarker(server=RawMcpServerKey("ast-grep"), any_files=_rel("sgconfig.yml")),
    McpWorkspaceMarker(
        server=RawMcpServerKey("idea"),
        any_files=_rel(
            "pom.xml",
            "build.gradle",
            "build.gradle.kts",
            "settings.gradle",
            "settings.gradle.kts",
        ),
    ),
    McpWorkspaceMarker(
        server=RawMcpServerKey("context7"),
        any_files=_rel("package.json", "pyproject.toml", "Cargo.toml", "go.mod"),
    ),
)


def _baseline_aliases() -> PersistentMap[McpServerKey, tuple[McpServerKey, ...]]:
    return pmap_from(
        {
            RawMcpServerKey("cli-docs"): (
                RawMcpServerKey("claude-code-docs"),
                RawMcpServerKey("openai-docs"),
                RawMcpServerKey("github-docs"),
            )
        }
    )


class McpFleetPolicy(FrozenBase):
    """Fleet-wide MCP server policy data (defaults reproduce the pre-catalog constants)."""

    disabled_servers: tuple[McpServerKey, ...] = _BASELINE_DISABLED
    project_only_servers: tuple[McpServerKey, ...] = _BASELINE_PROJECT_ONLY
    server_aliases: PersistentMap[McpServerKey, tuple[McpServerKey, ...]] = Field(
        default_factory=_baseline_aliases
    )
    workspace_markers: tuple[McpWorkspaceMarker, ...] = _BASELINE_MARKERS

    @model_validator(mode="after")
    def _validate_never_relaxes_baseline(self) -> McpFleetPolicy:
        if not set(_BASELINE_DISABLED) <= set(self.disabled_servers):
            raise ValueError("fleet_policy.disabled_servers cannot relax the built-in disabled set")
        if not set(_BASELINE_PROJECT_ONLY) <= set(self.project_only_servers):
            raise ValueError(
                "fleet_policy.project_only_servers cannot relax the built-in project-only set"
            )
        return self

    def disabled_names(self) -> frozenset[str]:
        """Return server names that fleet policy forbids in every scope."""
        return frozenset(str(name) for name in self.disabled_servers)

    def project_only_names(self) -> frozenset[str]:
        """Return server names that fleet policy forbids in user scope."""
        return frozenset(str(name) for name in self.project_only_servers)

    def expand_aliases(self, names: Sequence[str]) -> tuple[str, ...]:
        """Expand server group aliases preserving first-seen deterministic order."""
        alias_map = {
            str(key): tuple(str(v) for v in val) for key, val in self.server_aliases.items()
        }
        out: list[str] = []
        seen: set[str] = set()
        for name in names:
            for item in alias_map.get(name, (name,)):
                if item not in seen:
                    seen.add(item)
                    out.append(item)
        return tuple(out)


DEFAULT_MCP_FLEET_POLICY: Final[McpFleetPolicy] = McpFleetPolicy()

__all__ = [
    "DEFAULT_MCP_FLEET_POLICY",
    "McpFleetPolicy",
    "McpWorkspaceMarker",
]
