"""Schema-verified hook event tuples and typed path builders for harness profiles."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from artagon_agent_gen.domain.collections import PersistentMap, pmap_from
from artagon_agent_gen.domain.harnesses.capabilities import ArtifactSurface
from artagon_agent_gen.domain.harnesses.profile import ScopePaths
from artagon_agent_gen.domain.primitives import (
    EnvVarName,
    OsPlatform,
    PathTemplate,
    RawEnvVarName,
    RawPathTemplate,
    RawSafeRelPath,
    SafeRelPath,
)

# Exact 30 verified Claude Code hook events from claude/hooks.derived.schema.json [SOL-3].
CLAUDE_HOOK_EVENTS: Final[tuple[str, ...]] = (
    "ConfigChange",
    "CwdChanged",
    "Elicitation",
    "ElicitationResult",
    "FileChanged",
    "InstructionsLoaded",
    "MessageDisplay",
    "Notification",
    "PermissionDenied",
    "PermissionRequest",
    "PostCompact",
    "PostToolBatch",
    "PostToolUse",
    "PostToolUseFailure",
    "PreCompact",
    "PreToolUse",
    "SessionEnd",
    "SessionStart",
    "Setup",
    "Stop",
    "StopFailure",
    "SubagentStart",
    "SubagentStop",
    "TaskCompleted",
    "TaskCreated",
    "TeammateIdle",
    "UserPromptExpansion",
    "UserPromptSubmit",
    "WorktreeCreate",
    "WorktreeRemove",
)

# Exact 10 verified Codex hook events from codex/hooks.derived.schema.json [SOL-3].
CODEX_HOOK_EVENTS: Final[tuple[str, ...]] = (
    "PermissionRequest",
    "PostCompact",
    "PostToolUse",
    "PreCompact",
    "PreToolUse",
    "SessionStart",
    "Stop",
    "SubagentStart",
    "SubagentStop",
    "UserPromptSubmit",
)

# Exact 13 native camelCase + 13 compat PascalCase Copilot hook events from copilot/hooks.derived.schema.json.
COPILOT_HOOK_EVENTS: Final[tuple[str, ...]] = (
    "agentStop",
    "errorOccurred",
    "notification",
    "permissionRequest",
    "postToolUse",
    "postToolUseFailure",
    "preCompact",
    "preToolUse",
    "sessionEnd",
    "sessionStart",
    "subagentStart",
    "subagentStop",
    "userPromptSubmitted",
)

COPILOT_PASCAL_HOOK_EVENTS: Final[tuple[str, ...]] = (
    "AgentStop",
    "ErrorOccurred",
    "Notification",
    "PermissionRequest",
    "PostToolUse",
    "PostToolUseFailure",
    "PreCompact",
    "PreToolUse",
    "SessionEnd",
    "SessionStart",
    "SubagentStart",
    "SubagentStop",
    "UserPromptSubmitted",
)

ANTIGRAVITY_HOOK_EVENTS: Final[tuple[str, ...]] = (
    "PostInvocation",
    "PostToolUse",
    "PreInvocation",
    "PreToolUse",
    "SessionStart",
    "Stop",
)

KIMI_HOOK_EVENTS: Final[tuple[str, ...]] = (
    "PermissionRequest",
    "PermissionResult",
    "PostToolUse",
    "PreToolUse",
    "SessionStart",
    "Stop",
    "UserPromptSubmit",
)

CURSOR_HOOK_EVENTS: Final[tuple[str, ...]] = (
    "afterAgentResponse",
    "afterAgentThought",
    "afterFileEdit",
    "afterMCPExecution",
    "afterShellExecution",
    "afterTabFileEdit",
    "beforeMCPExecution",
    "beforeReadFile",
    "beforeShellExecution",
    "beforeSubmitPrompt",
    "beforeTabFileRead",
    "postToolUse",
    "postToolUseFailure",
    "preCompact",
    "preToolUse",
    "sessionEnd",
    "sessionStart",
    "stop",
    "subagentStart",
    "subagentStop",
)


def rel_paths(*paths: str) -> tuple[SafeRelPath, ...]:
    """Construct typed SafeRelPath tuples for static registry literals."""
    return tuple(RawSafeRelPath(path) for path in paths)


def path_templates(*templates: str) -> tuple[PathTemplate, ...]:
    """Construct typed PathTemplate tuples for static registry literals."""
    return tuple(RawPathTemplate(template) for template in templates)


def env_vars(*names: str) -> tuple[EnvVarName, ...]:
    """Construct typed EnvVarName tuples for static registry literals."""
    return tuple(RawEnvVarName(name) for name in names)


def paths_map(
    entries: Mapping[ArtifactSurface, ScopePaths],
) -> PersistentMap[ArtifactSurface, ScopePaths]:
    """Build a typed PersistentMap for HarnessProfile.paths with literal-key inference."""
    return pmap_from(entries)


def admin_map(
    entries: Mapping[OsPlatform, tuple[str, ...]],
) -> PersistentMap[OsPlatform, tuple[str, ...]]:
    """Build a typed PersistentMap for ScopePaths.admin with OsPlatform key inference."""
    return pmap_from(entries)


__all__ = [
    "ANTIGRAVITY_HOOK_EVENTS",
    "CLAUDE_HOOK_EVENTS",
    "CODEX_HOOK_EVENTS",
    "COPILOT_HOOK_EVENTS",
    "COPILOT_PASCAL_HOOK_EVENTS",
    "CURSOR_HOOK_EVENTS",
    "KIMI_HOOK_EVENTS",
    "admin_map",
    "env_vars",
    "path_templates",
    "paths_map",
    "rel_paths",
]
