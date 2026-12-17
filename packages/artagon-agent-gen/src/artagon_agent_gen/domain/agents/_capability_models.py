"""Discriminated ToolCapability ADT models (zero defaults on kind tags)."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field

from artagon_agent_gen.domain.agents._capability_tables import CapabilityAccess
from artagon_agent_gen.domain.base import FrozenBase
from artagon_agent_gen.domain.harnesses.ids import AgentTargetId
from artagon_agent_gen.domain.mcp.policy import ActiveMcpServerKey
from artagon_agent_gen.domain.primitives import (
    AgentSlug,
    McpToolPattern,
    RawMcpToolPattern,
    SingleLineDescription,
)


class FileRead(FrozenBase):
    """Read local file contents."""

    kind: Literal["file_read"]


class DirList(FrozenBase):
    """List directory entries."""

    kind: Literal["dir_list"]


class FileGlob(FrozenBase):
    """Find files by glob pattern."""

    kind: Literal["file_glob"]


class FileSearch(FrozenBase):
    """Search file contents by text or regex."""

    kind: Literal["file_search"]


class CodebaseSearch(FrozenBase):
    """Unified codebase search across filenames and file contents."""

    kind: Literal["codebase_search"]


class FileWrite(FrozenBase):
    """Create or overwrite files."""

    kind: Literal["file_write"]


class FileEdit(FrozenBase):
    """Edit or patch existing files."""

    kind: Literal["file_edit"]


class NotebookEdit(FrozenBase):
    """Edit Jupyter notebook cells."""

    kind: Literal["notebook_edit"]


class ShellExec(FrozenBase):
    """Execute shell commands tagged as read_only or read_write."""

    kind: Literal["shell_exec"]
    mode: Literal["read_only", "read_write"] = "read_only"
    allowed_commands: tuple[SingleLineDescription, ...] = ()


class WebSearch(FrozenBase):
    """Search the web."""

    kind: Literal["web_search"]


class WebFetch(FrozenBase):
    """Fetch remote URL contents."""

    kind: Literal["web_fetch"]


class TodoManage(FrozenBase):
    """Manage structured task or checklist progress."""

    kind: Literal["todo_manage"]


class MemoryAccess(FrozenBase):
    """Read or update agent memory stores."""

    kind: Literal["memory_access"]
    access: Literal["read", "write"] = "read"


class SubagentSpawn(FrozenBase):
    """Spawn nested subagents (empty allowed_agents means unrestricted)."""

    kind: Literal["subagent_spawn"]
    allowed_agents: tuple[AgentSlug, ...] = ()


class UserPrompt(FrozenBase):
    """Ask the user clarifying questions."""

    kind: Literal["user_prompt"]


class McpTool(FrozenBase):
    """Invoke an MCP server tool or wildcard glob."""

    kind: Literal["mcp_tool"]
    server: ActiveMcpServerKey
    tool_or_glob: McpToolPattern = RawMcpToolPattern("*")
    access: Literal["read", "write"] = "read"


class NativeToolEscapeHatch(FrozenBase):
    """Explicit target-scoped native tool escape hatch with mandatory access class."""

    kind: Literal["native_tool"]
    harness: AgentTargetId
    raw_name: SingleLineDescription
    access: CapabilityAccess = "read"
    reason: SingleLineDescription = "target-specific native tool"


type StaticCapability = (
    FileRead
    | DirList
    | FileGlob
    | FileSearch
    | CodebaseSearch
    | FileWrite
    | FileEdit
    | NotebookEdit
    | WebSearch
    | WebFetch
    | TodoManage
    | UserPrompt
)

type ToolCapability = Annotated[
    FileRead
    | DirList
    | FileGlob
    | FileSearch
    | CodebaseSearch
    | FileWrite
    | FileEdit
    | NotebookEdit
    | ShellExec
    | WebSearch
    | WebFetch
    | TodoManage
    | MemoryAccess
    | SubagentSpawn
    | UserPrompt
    | McpTool
    | NativeToolEscapeHatch,
    Field(discriminator="kind"),
]

__all__ = [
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
]
