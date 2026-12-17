"""Unified hook events, handler ADTs, trust context, and fail-closed hook projector."""

from __future__ import annotations

from artagon_agent_gen.domain.hooks.events import (
    CanonicalHookEvent,
    ClaudeHookEvent,
    ClaudeNativeHookEvent,
    CopilotHookEvent,
    CopilotNativeHookEvent,
    CoreHookEvent,
    HookEventRef,
    hook_event_from_wire_name,
    list_supported_hook_event_refs,
    project_hook_event_wire_name,
    require_hook_event_wire_name,
)
from artagon_agent_gen.domain.hooks.models import (
    AgentHook,
    CommandHook,
    HookBundle,
    HookHandler,
    HookRule,
    HookTrustDecision,
    HttpHook,
    OperatorTrustContext,
    PromptHook,
)
from artagon_agent_gen.domain.hooks.projector import (
    ProjectedHookRule,
    ProjectedHooks,
    build_exit2_fail_closed_shim,
    project_hook_bundle,
    project_hooks,
)

__all__ = [
    "AgentHook",
    "CanonicalHookEvent",
    "ClaudeHookEvent",
    "ClaudeNativeHookEvent",
    "CommandHook",
    "CopilotHookEvent",
    "CopilotNativeHookEvent",
    "CoreHookEvent",
    "HookBundle",
    "HookEventRef",
    "HookHandler",
    "HookRule",
    "HookTrustDecision",
    "HttpHook",
    "OperatorTrustContext",
    "ProjectedHookRule",
    "ProjectedHooks",
    "PromptHook",
    "build_exit2_fail_closed_shim",
    "hook_event_from_wire_name",
    "list_supported_hook_event_refs",
    "project_hook_bundle",
    "project_hook_event_wire_name",
    "project_hooks",
    "require_hook_event_wire_name",
]
