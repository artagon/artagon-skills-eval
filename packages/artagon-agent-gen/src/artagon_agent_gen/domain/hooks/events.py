"""Discriminated HookEventRef ADT and total per-harness wire-name projections."""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType
from typing import Annotated, Final, Literal, assert_never

from pydantic import Field

from artagon_agent_gen.domain.base import FrozenBase
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import HarnessId, HookTargetId


class CoreHookEvent(StrEnum):
    """Canonical 16 cross-harness lifecycle hook events."""

    SESSION_START = "session_start"
    SESSION_END = "session_end"
    USER_PROMPT_SUBMIT = "user_prompt_submit"
    PRE_TOOL_USE = "pre_tool_use"
    PERMISSION_REQUEST = "permission_request"
    PERMISSION_DENIED = "permission_denied"
    POST_TOOL_USE = "post_tool_use"
    POST_TOOL_USE_FAILURE = "post_tool_use_failure"
    SUBAGENT_START = "subagent_start"
    SUBAGENT_STOP = "subagent_stop"
    PRE_COMPACT = "pre_compact"
    POST_COMPACT = "post_compact"
    STOP = "stop"
    NOTIFICATION = "notification"
    PRE_INVOCATION = "pre_invocation"
    POST_INVOCATION = "post_invocation"


class ClaudeNativeHookEvent(StrEnum):
    """Remaining 16 Claude Code native hook events from claude/hooks.derived.schema.json."""

    SETUP = "setup"
    USER_PROMPT_EXPANSION = "user_prompt_expansion"
    POST_TOOL_BATCH = "post_tool_batch"
    MESSAGE_DISPLAY = "message_display"
    TASK_CREATED = "task_created"
    TASK_COMPLETED = "task_completed"
    STOP_FAILURE = "stop_failure"
    TEAMMATE_IDLE = "teammate_idle"
    INSTRUCTIONS_LOADED = "instructions_loaded"
    CONFIG_CHANGE = "config_change"
    CWD_CHANGED = "cwd_changed"
    FILE_CHANGED = "file_changed"
    WORKTREE_CREATE = "worktree_create"
    WORKTREE_REMOVE = "worktree_remove"
    ELICITATION = "elicitation"
    ELICITATION_RESULT = "elicitation_result"


class CopilotNativeHookEvent(StrEnum):
    """Copilot-specific lifecycle hook events outside CoreHookEvent."""

    AGENT_STOP = "agent_stop"
    ERROR_OCCURRED = "error_occurred"


class CanonicalHookEvent(FrozenBase):
    """Portable cross-harness hook event reference (zero default on kind tag)."""

    kind: Literal["canonical"]
    event: CoreHookEvent


class ClaudeHookEvent(FrozenBase):
    """Claude-native hook event reference (zero default on kind tag)."""

    kind: Literal["claude"]
    event: ClaudeNativeHookEvent


class CopilotHookEvent(FrozenBase):
    """Copilot-native hook event reference (zero default on kind tag)."""

    kind: Literal["copilot"]
    event: CopilotNativeHookEvent


type HookEventRef = Annotated[
    CanonicalHookEvent | ClaudeHookEvent | CopilotHookEvent,
    Field(discriminator="kind"),
]

_CLAUDE_CORE_WIRE: Final[Mapping[CoreHookEvent, str]] = MappingProxyType(
    {
        CoreHookEvent.SESSION_START: "SessionStart",
        CoreHookEvent.SESSION_END: "SessionEnd",
        CoreHookEvent.USER_PROMPT_SUBMIT: "UserPromptSubmit",
        CoreHookEvent.PRE_TOOL_USE: "PreToolUse",
        CoreHookEvent.PERMISSION_REQUEST: "PermissionRequest",
        CoreHookEvent.PERMISSION_DENIED: "PermissionDenied",
        CoreHookEvent.POST_TOOL_USE: "PostToolUse",
        CoreHookEvent.POST_TOOL_USE_FAILURE: "PostToolUseFailure",
        CoreHookEvent.SUBAGENT_START: "SubagentStart",
        CoreHookEvent.SUBAGENT_STOP: "SubagentStop",
        CoreHookEvent.PRE_COMPACT: "PreCompact",
        CoreHookEvent.POST_COMPACT: "PostCompact",
        CoreHookEvent.STOP: "Stop",
        CoreHookEvent.NOTIFICATION: "Notification",
    }
)

_CLAUDE_NATIVE_WIRE: Final[Mapping[ClaudeNativeHookEvent, str]] = MappingProxyType(
    {
        ClaudeNativeHookEvent.SETUP: "Setup",
        ClaudeNativeHookEvent.USER_PROMPT_EXPANSION: "UserPromptExpansion",
        ClaudeNativeHookEvent.POST_TOOL_BATCH: "PostToolBatch",
        ClaudeNativeHookEvent.MESSAGE_DISPLAY: "MessageDisplay",
        ClaudeNativeHookEvent.TASK_CREATED: "TaskCreated",
        ClaudeNativeHookEvent.TASK_COMPLETED: "TaskCompleted",
        ClaudeNativeHookEvent.STOP_FAILURE: "StopFailure",
        ClaudeNativeHookEvent.TEAMMATE_IDLE: "TeammateIdle",
        ClaudeNativeHookEvent.INSTRUCTIONS_LOADED: "InstructionsLoaded",
        ClaudeNativeHookEvent.CONFIG_CHANGE: "ConfigChange",
        ClaudeNativeHookEvent.CWD_CHANGED: "CwdChanged",
        ClaudeNativeHookEvent.FILE_CHANGED: "FileChanged",
        ClaudeNativeHookEvent.WORKTREE_CREATE: "WorktreeCreate",
        ClaudeNativeHookEvent.WORKTREE_REMOVE: "WorktreeRemove",
        ClaudeNativeHookEvent.ELICITATION: "Elicitation",
        ClaudeNativeHookEvent.ELICITATION_RESULT: "ElicitationResult",
    }
)

_CODEX_CORE_WIRE: Final[Mapping[CoreHookEvent, str]] = MappingProxyType(
    {
        CoreHookEvent.SESSION_START: "SessionStart",
        CoreHookEvent.USER_PROMPT_SUBMIT: "UserPromptSubmit",
        CoreHookEvent.PRE_TOOL_USE: "PreToolUse",
        CoreHookEvent.PERMISSION_REQUEST: "PermissionRequest",
        CoreHookEvent.POST_TOOL_USE: "PostToolUse",
        CoreHookEvent.SUBAGENT_START: "SubagentStart",
        CoreHookEvent.SUBAGENT_STOP: "SubagentStop",
        CoreHookEvent.PRE_COMPACT: "PreCompact",
        CoreHookEvent.POST_COMPACT: "PostCompact",
        CoreHookEvent.STOP: "Stop",
    }
)

_COPILOT_CORE_WIRE: Final[Mapping[CoreHookEvent, str]] = MappingProxyType(
    {
        CoreHookEvent.SESSION_START: "sessionStart",
        CoreHookEvent.SESSION_END: "sessionEnd",
        CoreHookEvent.USER_PROMPT_SUBMIT: "userPromptSubmitted",
        CoreHookEvent.PRE_TOOL_USE: "preToolUse",
        CoreHookEvent.PERMISSION_REQUEST: "permissionRequest",
        CoreHookEvent.POST_TOOL_USE: "postToolUse",
        CoreHookEvent.POST_TOOL_USE_FAILURE: "postToolUseFailure",
        CoreHookEvent.SUBAGENT_START: "subagentStart",
        CoreHookEvent.SUBAGENT_STOP: "subagentStop",
        CoreHookEvent.PRE_COMPACT: "preCompact",
        CoreHookEvent.NOTIFICATION: "notification",
    }
)

_COPILOT_NATIVE_WIRE: Final[Mapping[CopilotNativeHookEvent, str]] = MappingProxyType(
    {
        CopilotNativeHookEvent.AGENT_STOP: "agentStop",
        CopilotNativeHookEvent.ERROR_OCCURRED: "errorOccurred",
    }
)

_ANTIGRAVITY_CORE_WIRE: Final[Mapping[CoreHookEvent, str]] = MappingProxyType(
    {
        CoreHookEvent.SESSION_START: "SessionStart",
        CoreHookEvent.PRE_INVOCATION: "PreInvocation",
        CoreHookEvent.POST_INVOCATION: "PostInvocation",
        CoreHookEvent.PRE_TOOL_USE: "PreToolUse",
        CoreHookEvent.POST_TOOL_USE: "PostToolUse",
        CoreHookEvent.STOP: "Stop",
    }
)

_KIMI_CORE_WIRE: Final[Mapping[CoreHookEvent, str]] = MappingProxyType(
    {
        CoreHookEvent.SESSION_START: "SessionStart",
        CoreHookEvent.USER_PROMPT_SUBMIT: "UserPromptSubmit",
        CoreHookEvent.PRE_TOOL_USE: "PreToolUse",
        CoreHookEvent.PERMISSION_REQUEST: "PermissionRequest",
        CoreHookEvent.POST_TOOL_USE: "PostToolUse",
        CoreHookEvent.STOP: "Stop",
    }
)

_GROK_CORE_WIRE: Final[Mapping[CoreHookEvent, str]] = MappingProxyType(
    {
        CoreHookEvent.SESSION_START: "SessionStart",
        CoreHookEvent.USER_PROMPT_SUBMIT: "UserPromptSubmit",
        CoreHookEvent.PRE_TOOL_USE: "PreToolUse",
        CoreHookEvent.POST_TOOL_USE: "PostToolUse",
        CoreHookEvent.STOP: "Stop",
    }
)

_CORE_WIRE_BY_TARGET: Final[Mapping[HookTargetId, Mapping[CoreHookEvent, str]]] = MappingProxyType(
    {
        HarnessId.CLAUDE: _CLAUDE_CORE_WIRE,
        HarnessId.CODEX: _CODEX_CORE_WIRE,
        HarnessId.COPILOT: _COPILOT_CORE_WIRE,
        HarnessId.ANTIGRAVITY: _ANTIGRAVITY_CORE_WIRE,
        HarnessId.KIMI: _KIMI_CORE_WIRE,
        HarnessId.GROK: _GROK_CORE_WIRE,
    }
)


def _build_reverse_wire_map(target: HookTargetId) -> Mapping[str, HookEventRef]:
    rev: dict[str, HookEventRef] = {
        wire: CanonicalHookEvent(kind="canonical", event=core_ev)
        for core_ev, wire in _CORE_WIRE_BY_TARGET[target].items()
    }
    if target is HarnessId.CLAUDE:
        for claude_ev, wire in _CLAUDE_NATIVE_WIRE.items():
            rev[wire] = ClaudeHookEvent(kind="claude", event=claude_ev)
    elif target is HarnessId.COPILOT:
        for cop_ev, wire in _COPILOT_NATIVE_WIRE.items():
            rev[wire] = CopilotHookEvent(kind="copilot", event=cop_ev)
    return MappingProxyType(rev)


_REVERSE_WIRE_BY_TARGET: Final[Mapping[HookTargetId, Mapping[str, HookEventRef]]] = (
    MappingProxyType({target: _build_reverse_wire_map(target) for target in _CORE_WIRE_BY_TARGET})
)


def project_hook_event_wire_name(ref: HookEventRef, target: HookTargetId) -> str | None:
    """Project a HookEventRef to its exact harness wire string, or None if unsupported."""
    match ref:
        case CanonicalHookEvent():
            return _CORE_WIRE_BY_TARGET[target].get(ref.event)
        case ClaudeHookEvent():
            return _CLAUDE_NATIVE_WIRE[ref.event] if target is HarnessId.CLAUDE else None
        case CopilotHookEvent():
            return _COPILOT_NATIVE_WIRE[ref.event] if target is HarnessId.COPILOT else None
    assert_never(ref)


def require_hook_event_wire_name(ref: HookEventRef, target: HookTargetId) -> str:
    """Resolve exact harness wire string for a HookEventRef, failing closed if unsupported."""
    wire = project_hook_event_wire_name(ref, target)
    if wire is None:
        raise DomainError(
            "Hook event is not supported by target harness",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )
    return wire


def hook_event_from_wire_name(target: HookTargetId, wire_name: str) -> HookEventRef:
    """Resolve a target harness wire event name back to its canonical HookEventRef."""
    ref = _REVERSE_WIRE_BY_TARGET[target].get(wire_name)
    if ref is None:
        raise DomainError(
            "Unknown hook wire event name for target harness",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    return ref


def list_supported_hook_event_refs(target: HookTargetId) -> tuple[HookEventRef, ...]:
    """Return all HookEventRefs supported by target sorted canonically by wire name."""
    rev = _REVERSE_WIRE_BY_TARGET[target]
    return tuple(rev[wire] for wire in sorted(rev))


__all__ = [
    "CanonicalHookEvent",
    "ClaudeHookEvent",
    "ClaudeNativeHookEvent",
    "CopilotHookEvent",
    "CopilotNativeHookEvent",
    "CoreHookEvent",
    "HookEventRef",
    "hook_event_from_wire_name",
    "list_supported_hook_event_refs",
    "project_hook_event_wire_name",
    "require_hook_event_wire_name",
]
