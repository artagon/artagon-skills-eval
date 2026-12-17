"""Immutable CapabilitySet and ergonomic Capabilities DSL factory supplying kind tags."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Literal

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
    ShellExec,
    SubagentSpawn,
    TodoManage,
    ToolCapability,
    UserPrompt,
    WebFetch,
    WebSearch,
)
from artagon_agent_gen.domain.agents._capability_tables import CapabilityAccess
from artagon_agent_gen.domain.harnesses.ids import AgentTargetId
from artagon_agent_gen.domain.primitives import (
    RawAgentSlug,
    RawMcpServerKey,
    RawMcpToolPattern,
)


class CapabilitySet:
    """Immutable composable capability collection for Python DSL authoring."""

    __slots__ = ("_items",)

    def __init__(self, items: Iterable[ToolCapability] = ()) -> None:
        deduped: list[ToolCapability] = []
        for item in items:
            if item not in deduped:
                deduped.append(item)
        self._items: tuple[ToolCapability, ...] = tuple(deduped)

    def __or__(self, other: CapabilitySet | ToolCapability) -> CapabilitySet:
        if isinstance(other, CapabilitySet):
            return CapabilitySet((*self._items, *other._items))
        return CapabilitySet((*self._items, other))

    def to_tuple(self) -> tuple[ToolCapability, ...]:
        return self._items

    def __iter__(self) -> Iterator[ToolCapability]:
        return iter(self._items)

    def __len__(self) -> int:
        return len(self._items)


class Capabilities:
    """Ergonomic Python DSL factory supplying required kind tags automatically."""

    @staticmethod
    def read_only_fs() -> CapabilitySet:
        return CapabilitySet(
            (
                FileRead(kind="file_read"),
                FileSearch(kind="file_search"),
                FileGlob(kind="file_glob"),
                DirList(kind="dir_list"),
            )
        )

    @staticmethod
    def read_write_fs() -> CapabilitySet:
        return CapabilitySet(
            (
                FileRead(kind="file_read"),
                FileSearch(kind="file_search"),
                FileGlob(kind="file_glob"),
                DirList(kind="dir_list"),
                FileWrite(kind="file_write"),
                FileEdit(kind="file_edit"),
            )
        )

    @staticmethod
    def codebase_search() -> CapabilitySet:
        return CapabilitySet((CodebaseSearch(kind="codebase_search"),))

    @staticmethod
    def shell_ro(*allowed_commands: str) -> CapabilitySet:
        return CapabilitySet(
            (ShellExec(kind="shell_exec", mode="read_only", allowed_commands=allowed_commands),)
        )

    @staticmethod
    def shell_rw(*allowed_commands: str) -> CapabilitySet:
        return CapabilitySet(
            (ShellExec(kind="shell_exec", mode="read_write", allowed_commands=allowed_commands),)
        )

    @staticmethod
    def web() -> CapabilitySet:
        return CapabilitySet((WebSearch(kind="web_search"), WebFetch(kind="web_fetch")))

    @staticmethod
    def todo() -> CapabilitySet:
        return CapabilitySet((TodoManage(kind="todo_manage"),))

    @staticmethod
    def memory(*, access: Literal["read", "write"] = "read") -> CapabilitySet:
        return CapabilitySet((MemoryAccess(kind="memory_access", access=access),))

    @staticmethod
    def mcp(
        server: str,
        *tools: str,
        access: Literal["read", "write"] = "read",
    ) -> CapabilitySet:
        patterns = tools if tools else ("*",)
        return CapabilitySet(
            tuple(
                McpTool(
                    kind="mcp_tool",
                    server=RawMcpServerKey(server),
                    tool_or_glob=RawMcpToolPattern(p),
                    access=access,
                )
                for p in patterns
            )
        )

    @staticmethod
    def subagents(*allowed_agents: str) -> CapabilitySet:
        return CapabilitySet(
            (
                SubagentSpawn(
                    kind="subagent_spawn",
                    allowed_agents=tuple(RawAgentSlug(a) for a in allowed_agents),
                ),
            )
        )

    @staticmethod
    def user_prompt() -> CapabilitySet:
        return CapabilitySet((UserPrompt(kind="user_prompt"),))

    @staticmethod
    def native(
        harness: AgentTargetId,
        raw_name: str,
        *,
        access: CapabilityAccess = "read",
        reason: str = "target-specific native tool",
    ) -> CapabilitySet:
        return CapabilitySet(
            (
                NativeToolEscapeHatch(
                    kind="native_tool",
                    harness=harness,
                    raw_name=raw_name,
                    access=access,
                    reason=reason,
                ),
            )
        )

    @staticmethod
    def of(*items: ToolCapability) -> CapabilitySet:
        return CapabilitySet(items)


__all__ = [
    "Capabilities",
    "CapabilitySet",
]
