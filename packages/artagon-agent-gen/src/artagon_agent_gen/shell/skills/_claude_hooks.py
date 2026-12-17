"""Pure Claude Code SKILL.md frontmatter hook serializer over ProjectedHooks."""

from __future__ import annotations

from collections.abc import Mapping
from typing import assert_never

from artagon_agent_gen.domain.hooks.models import (
    AgentHook,
    CommandHook,
    HttpHook,
    PolicyHook,
    PromptHook,
)
from artagon_agent_gen.domain.hooks.policy import policy_hook_not_natively_projectable
from artagon_agent_gen.domain.hooks.projector import ProjectedHookRule, ProjectedHooks
from artagon_agent_gen.domain.security.secrets import (
    EnvRefValue,
    LiteralSecretValue,
    McpSecretOrRef,
)


def _format_secret_or_ref(value: McpSecretOrRef) -> str:
    match value:
        case EnvRefValue(env_var=env_var):
            return f"${{{env_var}}}"
        case LiteralSecretValue(value=secret):
            return secret.get_secret_value()
    assert_never(value)


def _format_secret_map[K: str](mapping: Mapping[K, McpSecretOrRef]) -> dict[str, str]:
    return {str(k): _format_secret_or_ref(mapping[k]) for k in sorted(mapping, key=str)}


def _attach_common_hook_fields(
    entry: dict[str, object],
    *,
    status_message: str | None,
    timeout_sec: int | None,
) -> None:
    if status_message is not None:
        entry["statusMessage"] = status_message
    if timeout_sec is not None:
        entry["timeout"] = timeout_sec


def _serialize_command_hook(
    projected: ProjectedHookRule,
    handler: CommandHook,
) -> dict[str, object]:
    entry: dict[str, object] = {
        "type": "command",
        "command": projected.effective_command or str(handler.command),
    }
    if handler.args and not projected.fail_closed_wrapped:
        entry["args"] = [str(arg) for arg in handler.args]
    if handler.cwd is not None:
        entry["cwd"] = str(handler.cwd)
    if handler.env:
        entry["env"] = _format_secret_map(handler.env)
    if handler.once:
        entry["once"] = True
    if handler.async_exec:
        entry["async"] = True
    _attach_common_hook_fields(
        entry,
        status_message=handler.status_message,
        timeout_sec=projected.rule.timeout_sec,
    )
    return entry


def _serialize_http_hook(
    projected: ProjectedHookRule,
    handler: HttpHook,
) -> dict[str, object]:
    entry: dict[str, object] = {"type": "http", "url": handler.url}
    if handler.headers:
        entry["headers"] = _format_secret_map(handler.headers)
    if handler.allowed_env_vars:
        entry["allowedEnvVars"] = [str(var) for var in handler.allowed_env_vars]
    _attach_common_hook_fields(
        entry,
        status_message=handler.status_message,
        timeout_sec=projected.rule.timeout_sec,
    )
    return entry


def _serialize_claude_hook_handler(projected: ProjectedHookRule) -> dict[str, object]:
    handler = projected.rule.handler
    match handler:
        case CommandHook():
            return _serialize_command_hook(projected, handler)
        case HttpHook():
            return _serialize_http_hook(projected, handler)
        case PromptHook():
            entry: dict[str, object] = {"type": "prompt", "prompt": handler.prompt}
            _attach_common_hook_fields(
                entry,
                status_message=handler.status_message,
                timeout_sec=projected.rule.timeout_sec,
            )
            return entry
        case AgentHook():
            entry = {"type": "agent", "prompt": handler.prompt}
            if handler.agent is not None:
                entry["agent"] = str(handler.agent)
            _attach_common_hook_fields(
                entry,
                status_message=handler.status_message,
                timeout_sec=projected.rule.timeout_sec,
            )
            return entry
        case PolicyHook():
            raise policy_hook_not_natively_projectable()
    assert_never(handler)


def serialize_claude_skill_hooks(projected: ProjectedHooks) -> dict[str, list[dict[str, object]]]:
    """Serialize ProjectedHooks into Claude SKILL.md frontmatter event -> matcher-group wire dict."""
    events_map: dict[str, dict[str | None, list[dict[str, object]]]] = {}
    for item in projected.rules:
        matcher_groups = events_map.setdefault(item.wire_event, {})
        matcher_groups.setdefault(item.rule.matcher, []).append(
            _serialize_claude_hook_handler(item)
        )
    result: dict[str, list[dict[str, object]]] = {}
    for event_name in sorted(events_map):
        groups: list[dict[str, object]] = []
        for matcher, handlers in events_map[event_name].items():
            group: dict[str, object] = {}
            if matcher is not None:
                group["matcher"] = matcher
            group["hooks"] = handlers
            groups.append(group)
        result[event_name] = groups
    return result


__all__ = ["serialize_claude_skill_hooks"]
