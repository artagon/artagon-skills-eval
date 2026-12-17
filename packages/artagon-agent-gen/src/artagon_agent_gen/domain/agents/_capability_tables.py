"""Pure target tool-projection lookup tables across the 9 active agent targets."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final, Literal

from artagon_agent_gen.domain.harnesses.ids import AgentTargetId, HarnessId

type CapabilityAccess = Literal["read", "write", "exec"]

type StaticCapabilityKind = Literal[
    "file_read",
    "dir_list",
    "file_glob",
    "file_search",
    "codebase_search",
    "file_write",
    "file_edit",
    "notebook_edit",
    "web_search",
    "web_fetch",
    "todo_manage",
    "user_prompt",
]

STATIC_ACCESS: Final[Mapping[StaticCapabilityKind, CapabilityAccess]] = MappingProxyType(
    {
        "file_read": "read",
        "dir_list": "read",
        "file_glob": "read",
        "file_search": "read",
        "codebase_search": "read",
        "file_write": "write",
        "file_edit": "write",
        "notebook_edit": "write",
        "web_search": "read",
        "web_fetch": "read",
        "todo_manage": "read",
        "user_prompt": "read",
    }
)

_ANTIGRAVITY_PROJECTIONS: Final[Mapping[StaticCapabilityKind, tuple[str, ...]]] = MappingProxyType(
    {
        "file_read": ("view_file",),
        "dir_list": ("list_dir",),
        "file_glob": ("find_by_name",),
        "file_search": ("grep_search",),
        "codebase_search": ("find_by_name", "grep_search"),
        "file_write": ("write_to_file",),
        "file_edit": ("replace_file_content", "multi_replace_file_content"),
        "notebook_edit": ("replace_file_content",),
        "web_search": ("search_web",),
        "web_fetch": ("read_url_content",),
        "todo_manage": ("update_steps",),
        "user_prompt": ("ask_question",),
    }
)

STATIC_PROJECTIONS: Final[
    Mapping[AgentTargetId, Mapping[StaticCapabilityKind, tuple[str, ...]]]
] = MappingProxyType(
    {
        HarnessId.CLAUDE: MappingProxyType(
            {
                "file_read": ("Read",),
                "dir_list": ("Glob",),
                "file_glob": ("Glob",),
                "file_search": ("Grep",),
                "codebase_search": ("Glob", "Grep"),
                "file_write": ("Write",),
                "file_edit": ("Edit",),
                "notebook_edit": ("NotebookEdit",),
                "web_search": ("WebSearch",),
                "web_fetch": ("WebFetch",),
                "todo_manage": ("TodoWrite",),
                "user_prompt": ("AskUserQuestion",),
            }
        ),
        HarnessId.KIMI: MappingProxyType(
            {
                "file_read": ("Read",),
                "dir_list": ("Glob",),
                "file_glob": ("Glob",),
                "file_search": ("Grep",),
                "codebase_search": ("Glob", "Grep"),
                "file_write": ("Write",),
                "file_edit": ("Edit",),
                "notebook_edit": ("Edit",),
                "web_search": ("WebSearch",),
                "web_fetch": ("WebFetch",),
                "todo_manage": ("TodoWrite",),
                "user_prompt": ("AskUserQuestion",),
            }
        ),
        HarnessId.COPILOT: MappingProxyType(
            {
                "file_read": ("read",),
                "dir_list": ("search",),
                "file_glob": ("search",),
                "file_search": ("search",),
                "codebase_search": ("search",),
                "file_write": ("edit",),
                "file_edit": ("edit",),
                "notebook_edit": ("edit",),
                "web_search": ("web",),
                "web_fetch": ("web",),
                "todo_manage": ("todo",),
                "user_prompt": (),
            }
        ),
        HarnessId.ANTIGRAVITY: _ANTIGRAVITY_PROJECTIONS,
        HarnessId.ANTIGRAVITY_IDE: _ANTIGRAVITY_PROJECTIONS,
        HarnessId.CURSOR: MappingProxyType(dict.fromkeys(STATIC_ACCESS, ())),
        HarnessId.CODEX: MappingProxyType(
            {
                "file_read": (),
                "dir_list": (),
                "file_glob": (),
                "file_search": (),
                "codebase_search": (),
                "file_write": (),
                "file_edit": (),
                "notebook_edit": (),
                "web_search": (),
                "web_fetch": (),
                "todo_manage": (),
                "user_prompt": (),
            }
        ),
        HarnessId.OPENCODE: MappingProxyType(
            {
                "file_read": ("read",),
                "dir_list": ("glob",),
                "file_glob": ("glob",),
                "file_search": ("grep",),
                "codebase_search": ("glob", "grep"),
                "file_write": ("edit",),
                "file_edit": ("edit",),
                "notebook_edit": ("edit",),
                "web_search": ("websearch",),
                "web_fetch": ("webfetch",),
                "todo_manage": ("todowrite", "todoread"),
                "user_prompt": (),
            }
        ),
        HarnessId.GEMINI: MappingProxyType(
            {
                "file_read": ("read_file",),
                "dir_list": ("list_directory",),
                "file_glob": ("glob",),
                "file_search": ("grep_search",),
                "codebase_search": ("glob", "grep_search"),
                "file_write": ("write_file",),
                "file_edit": ("replace",),
                "notebook_edit": ("replace",),
                "web_search": ("google_web_search",),
                "web_fetch": ("web_fetch",),
                "todo_manage": (),
                "user_prompt": (),
            }
        ),
        HarnessId.NTM: MappingProxyType(
            {
                "file_read": (),
                "dir_list": (),
                "file_glob": (),
                "file_search": (),
                "codebase_search": (),
                "file_write": (),
                "file_edit": (),
                "notebook_edit": (),
                "web_search": (),
                "web_fetch": (),
                "todo_manage": (),
                "user_prompt": (),
            }
        ),
        HarnessId.CAO: MappingProxyType(
            {
                "file_read": ("fs_read",),
                "dir_list": ("fs_list",),
                "file_glob": ("fs_list",),
                "file_search": ("fs_read",),
                "codebase_search": ("fs_read", "fs_list"),
                "file_write": ("fs_write",),
                "file_edit": ("fs_write",),
                "notebook_edit": ("fs_write",),
                "web_search": ("web_fetch",),
                "web_fetch": ("web_fetch",),
                "todo_manage": (),
                "user_prompt": (),
            }
        ),
    }
)

SHELL_TOOLS: Final[Mapping[AgentTargetId, tuple[str, ...]]] = MappingProxyType(
    {
        HarnessId.CLAUDE: ("Bash",),
        HarnessId.KIMI: ("Bash",),
        HarnessId.COPILOT: ("execute",),
        HarnessId.ANTIGRAVITY: ("run_command",),
        HarnessId.ANTIGRAVITY_IDE: ("run_command",),
        HarnessId.CURSOR: (),
        HarnessId.CODEX: (),
        HarnessId.OPENCODE: ("bash",),
        HarnessId.GEMINI: ("run_shell_command",),
        HarnessId.NTM: (),
        HarnessId.CAO: ("execute_bash",),
    }
)

SUBAGENT_TOOLS: Final[Mapping[AgentTargetId, tuple[str, ...]]] = MappingProxyType(
    {
        HarnessId.CLAUDE: ("Agent",),
        HarnessId.KIMI: ("Agent",),
        HarnessId.COPILOT: ("agent",),
        HarnessId.ANTIGRAVITY: ("invoke_subagent",),
        HarnessId.ANTIGRAVITY_IDE: ("invoke_subagent",),
        HarnessId.CURSOR: (),
        HarnessId.CODEX: (),
        HarnessId.OPENCODE: ("task",),
        HarnessId.GEMINI: (),
        HarnessId.NTM: (),
        HarnessId.CAO: (),
    }
)

LEGACY_KIMI_TOOL_MAP: Final[Mapping[StaticCapabilityKind, tuple[str, ...]]] = MappingProxyType(
    {
        "file_read": ("kimi_cli.tools.file:ReadFile",),
        "dir_list": ("kimi_cli.tools.file:Glob",),
        "file_glob": ("kimi_cli.tools.file:Glob",),
        "file_search": ("kimi_cli.tools.file:Grep",),
        "codebase_search": ("kimi_cli.tools.file:Glob", "kimi_cli.tools.file:Grep"),
        "file_write": ("kimi_cli.tools.file:WriteFile",),
        "file_edit": ("kimi_cli.tools.file:StrReplaceFile",),
        "notebook_edit": ("kimi_cli.tools.file:StrReplaceFile",),
        "web_search": ("kimi_cli.tools.web:SearchWeb",),
        "web_fetch": ("kimi_cli.tools.web:FetchURL",),
        "todo_manage": (),
        "user_prompt": (),
    }
)

__all__ = [
    "LEGACY_KIMI_TOOL_MAP",
    "SHELL_TOOLS",
    "STATIC_ACCESS",
    "STATIC_PROJECTIONS",
    "SUBAGENT_TOOLS",
    "CapabilityAccess",
    "StaticCapabilityKind",
]
