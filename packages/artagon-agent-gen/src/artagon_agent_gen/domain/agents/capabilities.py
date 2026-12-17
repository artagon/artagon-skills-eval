"""ToolCapability projection helpers and deterministic OpenCode SubagentSpawn merger."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Literal, assert_never

from artagon_agent_gen.domain.agents._capability_dsl import Capabilities, CapabilitySet
from artagon_agent_gen.domain.agents._capability_models import (
    CodebaseSearch,
    DirList,
    FileEdit,
    FileGlob,
    FileRead,
    FileSearch,
    FileWrite,
    McpTool,
    MemoryAccess,
    NativeToolEscapeHatch,
    NotebookEdit,
    ShellExec,
    StaticCapability,
    SubagentSpawn,
    TodoManage,
    ToolCapability,
    UserPrompt,
    WebFetch,
    WebSearch,
)
from artagon_agent_gen.domain.agents._capability_tables import (
    LEGACY_KIMI_TOOL_MAP,
    SHELL_TOOLS,
    STATIC_ACCESS,
    STATIC_PROJECTIONS,
    SUBAGENT_TOOLS,
    CapabilityAccess,
)
from artagon_agent_gen.domain.collections import PersistentMap, pmap_from
from artagon_agent_gen.domain.harnesses.ids import AgentTargetId, HarnessId


def capability_access(cap: ToolCapability) -> CapabilityAccess:
    """Return access classification ('read', 'write', or 'exec') for a capability."""
    match cap:
        case (
            FileRead()
            | DirList()
            | FileGlob()
            | FileSearch()
            | CodebaseSearch()
            | FileWrite()
            | FileEdit()
            | NotebookEdit()
            | WebSearch()
            | WebFetch()
            | TodoManage()
            | UserPrompt()
        ):
            return STATIC_ACCESS[cap.kind]
        case ShellExec():
            return "write" if cap.mode == "read_write" else "exec"
        case MemoryAccess() | McpTool() | NativeToolEscapeHatch():
            return cap.access
        case SubagentSpawn():
            return "read"
    assert_never(cap)


def is_mutating_capability(cap: ToolCapability) -> bool:
    """Return True if a capability permits file, notebook, shell, memory, or MCP writes."""
    return capability_access(cap) == "write"


def project_mcp_tool(target: AgentTargetId, server: str, tool_or_glob: str) -> tuple[str, ...]:
    """Project a canonical MCP server + tool/glob into target-native tool syntax."""
    match target:
        case HarnessId.CLAUDE | HarnessId.KIMI:
            return (f"mcp__{server}__{tool_or_glob}",)
        case HarnessId.COPILOT:
            return (f"{server}/{tool_or_glob}",)
        case HarnessId.OPENCODE:
            return (f"{server}_{tool_or_glob}",)
        case HarnessId.GEMINI:
            return (f"mcp_{server}_{tool_or_glob}",)
        case HarnessId.CAO:
            return (f"@{server}",) if tool_or_glob == "*" else (f"@{server}/{tool_or_glob}",)
        case (
            HarnessId.ANTIGRAVITY
            | HarnessId.CODEX
            | HarnessId.NTM
            | HarnessId.CURSOR
            | HarnessId.ANTIGRAVITY_IDE
        ):
            return ()
    assert_never(target)


def project_capability(cap: ToolCapability, target: AgentTargetId) -> tuple[str, ...]:
    """Exhaustively project one canonical capability to zero or more target tool names."""
    match cap:
        case (
            FileRead()
            | DirList()
            | FileGlob()
            | FileSearch()
            | CodebaseSearch()
            | FileWrite()
            | FileEdit()
            | NotebookEdit()
            | WebSearch()
            | WebFetch()
            | TodoManage()
            | UserPrompt()
        ):
            return STATIC_PROJECTIONS[target][cap.kind]
        case ShellExec():
            return SHELL_TOOLS[target]
        case SubagentSpawn():
            return SUBAGENT_TOOLS[target]
        case MemoryAccess():
            return ()
        case McpTool():
            return project_mcp_tool(target, str(cap.server), str(cap.tool_or_glob))
        case NativeToolEscapeHatch():
            return (cap.raw_name,) if cap.harness is target else ()
    assert_never(cap)


def project_capabilities(
    capabilities: Iterable[ToolCapability],
    target: AgentTargetId,
) -> tuple[str, ...]:
    """Project and order-preserving deduplicate canonical capabilities for a target."""
    ordered: list[str] = []
    seen: set[str] = set()
    for cap in capabilities:
        for name in project_capability(cap, target):
            if name not in seen:
                seen.add(name)
                ordered.append(name)
    return tuple(ordered)


def project_legacy_kimi_capability(cap: ToolCapability) -> tuple[str, ...]:
    """Project a capability to archived kimi-cli Python module:ClassName tool names."""
    match cap:
        case (
            FileRead()
            | DirList()
            | FileGlob()
            | FileSearch()
            | CodebaseSearch()
            | FileWrite()
            | FileEdit()
            | NotebookEdit()
            | WebSearch()
            | WebFetch()
            | TodoManage()
            | UserPrompt()
        ):
            return LEGACY_KIMI_TOOL_MAP[cap.kind]
        case ShellExec():
            return ("kimi_cli.tools.shell:Shell",)
        case SubagentSpawn():
            return ("kimi_cli.tools.multiagent:Task",)
        case MemoryAccess() | McpTool():
            return ()
        case NativeToolEscapeHatch():
            return (cap.raw_name,) if cap.harness is HarnessId.KIMI else ()
    assert_never(cap)


def merge_opencode_subagent_permissions(
    capabilities: Iterable[ToolCapability],
) -> Literal["allow"] | PersistentMap[str, Literal["allow"]] | None:
    """Merge ALL SubagentSpawn entries deterministically for OpenCode `task` permissions."""
    subagents = [cap for cap in capabilities if isinstance(cap, SubagentSpawn)]
    if not subagents:
        return None
    if any(not cap.allowed_agents for cap in subagents):
        return "allow"
    merged = sorted({str(agent) for cap in subagents for agent in cap.allowed_agents})
    return pmap_from([(name, "allow") for name in merged])


__all__ = [
    "Capabilities",
    "CapabilityAccess",
    "CapabilitySet",
    "CodebaseSearch",
    "DirList",
    "FileEdit",
    "FileGlob",
    "FileRead",
    "FileSearch",
    "FileWrite",
    "McpTool",
    "MemoryAccess",
    "NativeToolEscapeHatch",
    "NotebookEdit",
    "ShellExec",
    "StaticCapability",
    "SubagentSpawn",
    "TodoManage",
    "ToolCapability",
    "UserPrompt",
    "WebFetch",
    "WebSearch",
    "capability_access",
    "is_mutating_capability",
    "merge_opencode_subagent_permissions",
    "project_capabilities",
    "project_capability",
    "project_legacy_kimi_capability",
    "project_mcp_tool",
]
