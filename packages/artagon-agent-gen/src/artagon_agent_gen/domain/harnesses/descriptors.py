"""Derived per-harness descriptors and cross-table consistency checks over HarnessProfile."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

from artagon_agent_gen.domain.harnesses.capabilities import JsonMcpCaps
from artagon_agent_gen.domain.harnesses.ids import (
    ACTIVE_AGENT_TARGETS,
    ACTIVE_MCP_TARGETS,
    ALL_MCP_TARGETS,
    HarnessId,
)
from artagon_agent_gen.domain.harnesses.profile import HarnessProfile, ScopePaths
from artagon_agent_gen.domain.primitives import SafeRelPath

_STANDALONE_MCP_KINDS: Final[frozenset[str]] = frozenset({"json", "jsonc", "toml"})

STAGED_COMMAND_REL_TEMPLATES: Final[Mapping[HarnessId, str]] = MappingProxyType(
    {
        HarnessId.CLAUDE: "claude/commands/{slug}.md",
        HarnessId.COPILOT: "com.github.copilot/prompts/{slug}.prompt.md",
        HarnessId.OPENCODE: "opencode/commands/{slug}.md",
        HarnessId.CURSOR: "cursor/commands/{slug}.md",
        HarnessId.GEMINI: "gemini/commands/{slug}.toml",
    }
)


@dataclass(frozen=True, slots=True, kw_only=True)
class HarnessDescriptor:
    """Read-only view joining id tables with one HarnessProfile (the single data source)."""

    harness_id: HarnessId
    is_agent_target: bool
    is_default_mcp_target: bool
    is_standalone_mcp_target: bool
    mcp_kind: str
    mcp_scope_paths: ScopePaths | None
    staged_command_rel_template: str | None
    project_command_paths: tuple[SafeRelPath, ...]
    manifest_paths: tuple[SafeRelPath, ...]
    leak_scan_paths: tuple[SafeRelPath, ...]

    def command_rel_template(self, *, staged: bool) -> str | None:
        """Return the staged template, or the first project-root command location."""
        if staged:
            return self.staged_command_rel_template
        return str(self.project_command_paths[0]) if self.project_command_paths else None


def describe_harness(profile: HarnessProfile) -> HarnessDescriptor:
    """Derive the descriptor for one profile without duplicating profile data."""
    hid = profile.harness_id
    mcp_paths = profile.paths.get("mcp")
    command_paths = profile.paths.get("commands")
    return HarnessDescriptor(
        harness_id=hid,
        is_agent_target=hid in ACTIVE_AGENT_TARGETS,
        is_default_mcp_target=hid in ACTIVE_MCP_TARGETS,
        is_standalone_mcp_target=hid in ALL_MCP_TARGETS,
        mcp_kind=profile.mcp.kind,
        mcp_scope_paths=mcp_paths,
        staged_command_rel_template=STAGED_COMMAND_REL_TEMPLATES.get(hid),
        project_command_paths=() if command_paths is None else command_paths.project,
        manifest_paths=profile.plugins.manifest_paths,
        leak_scan_paths=() if mcp_paths is None else mcp_paths.project,
    )


def _mcp_problems(profile: HarnessProfile, desc: HarnessDescriptor) -> list[str]:
    hid = profile.harness_id.value
    paths = desc.mcp_scope_paths
    has_paths = paths is not None and bool(paths.project or paths.user)
    file_based = desc.mcp_kind in _STANDALONE_MCP_KINDS
    standalone = desc.is_standalone_mcp_target
    checks = (
        (standalone and not file_based, "standalone MCP target without a file-based MCP format"),
        (standalone and not has_paths, "standalone MCP target without MCP scope paths"),
        (file_based and not standalone, "file-based MCP format is not a registered MCP target"),
        (desc.is_default_mcp_target and not standalone, "default MCP target is not standalone"),
    )
    return [f"{hid}: {message}" for failed, message in checks if failed]


def _json_caps_problems(profile: HarnessProfile, desc: HarnessDescriptor) -> list[str]:
    hid = profile.harness_id.value
    caps = profile.mcp
    paths = desc.mcp_scope_paths
    problems: list[str] = []
    if not isinstance(caps, JsonMcpCaps) or paths is None:
        return problems
    if caps.project_scope_supported != bool(paths.project):
        problems.append(f"{hid}: project_scope_supported disagrees with MCP project paths")
    if caps.jsonc_refusal and not paths.user:
        problems.append(f"{hid}: jsonc_refusal requires a user-scope MCP path")
    return problems


def _surface_problems(profile: HarnessProfile, desc: HarnessDescriptor) -> list[str]:
    hid = profile.harness_id.value
    problems: list[str] = []
    if desc.is_agent_target and profile.agents.format == "unsupported":
        problems.append(f"{hid}: agent target with unsupported agent format")
    if desc.staged_command_rel_template is not None and not profile.commands.supported:
        problems.append(f"{hid}: staged command template for unsupported commands surface")
    return problems


def find_descriptor_inconsistencies(profiles: Iterable[HarnessProfile]) -> tuple[str, ...]:
    """Return every disagreement between id tables and profiles, sorted deterministically."""
    problems: list[str] = []
    for profile in profiles:
        desc = describe_harness(profile)
        problems.extend(_mcp_problems(profile, desc))
        problems.extend(_json_caps_problems(profile, desc))
        problems.extend(_surface_problems(profile, desc))
    return tuple(sorted(problems))


__all__ = [
    "STAGED_COMMAND_REL_TEMPLATES",
    "HarnessDescriptor",
    "describe_harness",
    "find_descriptor_inconsistencies",
]
