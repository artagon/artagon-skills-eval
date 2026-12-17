"""Pure wire payload builders for Claude, Codex, and Copilot standalone hooks."""

from __future__ import annotations

import shlex
from collections.abc import Mapping, Sequence
from typing import Protocol, assert_never

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.hooks.models import (
    AgentHook,
    CommandHook,
    HttpHook,
    PolicyHook,
    PromptHook,
)
from artagon_agent_gen.domain.hooks.policy import policy_hook_not_natively_projectable
from artagon_agent_gen.domain.hooks.projector import ProjectedHookRule
from artagon_agent_gen.domain.security.secrets import (
    EnvRefValue,
    LiteralSecretValue,
    McpSecretOrRef,
)
from artagon_agent_gen.shims.terminal_safe import dumps_terminal_safe_json


class _HandlerBuilder(Protocol):
    def __call__(self, projected: ProjectedHookRule) -> dict[str, object]: ...


def format_secret_value(value: McpSecretOrRef) -> str:
    """Render an EnvRefValue as `${VAR}` or unwrap a LiteralSecretValue."""
    match value:
        case EnvRefValue(env_var=env_var):
            return f"${{{env_var}}}"
        case LiteralSecretValue(value=secret):
            return secret.get_secret_value()
    assert_never(value)


def format_secret_dict[K: str](mapping: Mapping[K, McpSecretOrRef]) -> dict[str, str]:
    """Build a canonically sorted string dict from a typed secret/ref mapping."""
    return {str(k): format_secret_value(mapping[k]) for k in sorted(mapping, key=str)}


def fold_command_string(
    handler: CommandHook,
    effective_command: str | None,
    *,
    wrapped: bool = False,
) -> str:
    """Fold a CommandHook + args into a single deterministic POSIX command string."""
    if wrapped and effective_command is not None:
        return effective_command
    exe = effective_command or str(handler.command)
    if handler.args:
        return shlex.join([exe, *(str(arg) for arg in handler.args)])
    return exe


def dump_pretty_json(payload: object, *, sort_keys: bool = False) -> str:
    """Serialize deterministic LF-only, terminal-safe (RFC 8259 UTF-16 escaped) pretty JSON."""
    try:
        return dumps_terminal_safe_json(payload, indent=2, sort_keys=sort_keys) + "\n"
    except ValueError as exc:
        raise DomainError(
            "Hook artifact contains an unpaired surrogate or non-finite number",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        ) from exc


def attach_status_and_timeout(
    item: dict[str, object],
    *,
    status_message: str | None,
    timeout_sec: int | None,
) -> None:
    """Attach optional statusMessage and timeout fields onto a hook handler dict."""
    if status_message is not None:
        item["statusMessage"] = status_message
    if timeout_sec is not None:
        item["timeout"] = timeout_sec


def _build_claude_command_handler(
    projected: ProjectedHookRule,
    handler: CommandHook,
) -> dict[str, object]:
    cmd_str = projected.effective_command or str(handler.command)
    item: dict[str, object] = {"type": "command", "command": cmd_str}
    if handler.args and not projected.fail_closed_wrapped:
        item["args"] = [str(arg) for arg in handler.args]
    if handler.cwd is not None:
        item["cwd"] = str(handler.cwd)
    if handler.env:
        item["env"] = format_secret_dict(handler.env)
    if handler.once:
        item["once"] = True
    if handler.async_exec:
        item["async"] = True
    attach_status_and_timeout(
        item,
        status_message=handler.status_message,
        timeout_sec=projected.rule.timeout_sec,
    )
    return item


def _build_claude_http_handler(
    projected: ProjectedHookRule,
    handler: HttpHook,
) -> dict[str, object]:
    item: dict[str, object] = {"type": "http", "url": handler.url}
    if handler.headers:
        item["headers"] = format_secret_dict(handler.headers)
    if handler.allowed_env_vars:
        item["allowedEnvVars"] = [str(var) for var in handler.allowed_env_vars]
    _attach_policy_route(item, projected)
    attach_status_and_timeout(
        item,
        status_message=handler.status_message,
        timeout_sec=projected.rule.timeout_sec,
    )
    return item


def _attach_policy_route(item: dict[str, object], projected: ProjectedHookRule) -> None:
    """Attach the Rust hook-server bearer header and Claude onFailure for policy routes."""
    route = projected.policy_route
    if route is None:
        return
    if route.bearer_env is not None:
        item["headers"] = {"Authorization": f"Bearer ${{{route.bearer_env}}}"}
    if route.on_failure_block:
        item["onFailure"] = "block"


def build_claude_handler(projected: ProjectedHookRule) -> dict[str, object]:
    """Build a single Claude-compatible hook handler wire dictionary."""
    handler = projected.rule.handler
    match handler:
        case CommandHook():
            return _build_claude_command_handler(projected, handler)
        case HttpHook():
            return _build_claude_http_handler(projected, handler)
        case PromptHook():
            item: dict[str, object] = {"type": "prompt", "prompt": handler.prompt}
            attach_status_and_timeout(
                item,
                status_message=handler.status_message,
                timeout_sec=projected.rule.timeout_sec,
            )
            return item
        case AgentHook():
            item = {"type": "agent", "prompt": handler.prompt}
            if handler.agent is not None:
                item["agent"] = str(handler.agent)
            attach_status_and_timeout(
                item,
                status_message=handler.status_message,
                timeout_sec=projected.rule.timeout_sec,
            )
            return item
        case PolicyHook():
            raise policy_hook_not_natively_projectable()
    assert_never(handler)


def matcher_groups_list(
    matcher_map: Mapping[str | None, list[dict[str, object]]],
) -> list[dict[str, object]]:
    """Convert an ordered matcher -> handlers mapping into wire matcher-group objects."""
    groups: list[dict[str, object]] = []
    for matcher, handlers in matcher_map.items():
        entry: dict[str, object] = {}
        if matcher is not None:
            entry["matcher"] = matcher
        entry["hooks"] = handlers
        groups.append(entry)
    return groups


def _group_by_event_and_matcher(
    projected_rules: Sequence[ProjectedHookRule],
    handler_builder: _HandlerBuilder,
) -> dict[str, list[dict[str, object]]]:
    events_map: dict[str, dict[str | None, list[dict[str, object]]]] = {}
    for proj in projected_rules:
        matcher_groups = events_map.setdefault(proj.wire_event, {})
        matcher_groups.setdefault(proj.rule.matcher, []).append(handler_builder(proj))
    return {name: matcher_groups_list(events_map[name]) for name in sorted(events_map)}


def build_claude_hooks_payload(
    projected_rules: Sequence[ProjectedHookRule],
    *,
    description: str | None = None,
) -> dict[str, object]:
    """Build a Claude Code `claude/hooks.json` payload matching claude/hooks.derived.schema.json."""
    doc: dict[str, object] = {}
    if description is not None:
        doc["description"] = description
    doc["hooks"] = _group_by_event_and_matcher(projected_rules, build_claude_handler)
    return doc


def _build_codex_handler(projected: ProjectedHookRule) -> dict[str, object]:
    handler = projected.rule.handler
    item: dict[str, object] = {"type": handler.kind}
    if isinstance(handler, CommandHook):
        item["command"] = fold_command_string(
            handler, projected.effective_command, wrapped=projected.fail_closed_wrapped
        )
        if handler.async_exec:
            item["async"] = True
    attach_status_and_timeout(
        item,
        status_message=handler.status_message,
        timeout_sec=projected.rule.timeout_sec,
    )
    return item


def build_codex_hooks_payload(
    projected_rules: Sequence[ProjectedHookRule],
) -> dict[str, object]:
    """Build a strict Codex `codex/hooks.json` payload matching codex/hooks.derived.schema.json."""
    return {"hooks": _group_by_event_and_matcher(projected_rules, _build_codex_handler)}


def _build_copilot_command(projected: ProjectedHookRule, handler: CommandHook) -> dict[str, object]:
    item: dict[str, object] = {
        "type": "command",
        "command": fold_command_string(
            handler, projected.effective_command, wrapped=projected.fail_closed_wrapped
        ),
    }
    if handler.cwd is not None:
        item["cwd"] = str(handler.cwd)
    if handler.env:
        item["env"] = format_secret_dict(handler.env)
    if projected.rule.timeout_sec is not None:
        item["timeoutSec"] = projected.rule.timeout_sec
    if projected.rule.matcher is not None:
        item["matcher"] = projected.rule.matcher
    return item


def _build_copilot_http(projected: ProjectedHookRule, handler: HttpHook) -> dict[str, object]:
    item: dict[str, object] = {"type": "http", "url": handler.url}
    if handler.headers:
        item["headers"] = format_secret_dict(handler.headers)
    if handler.allowed_env_vars:
        item["allowedEnvVars"] = [str(var) for var in handler.allowed_env_vars]
    if projected.rule.timeout_sec is not None:
        item["timeoutSec"] = projected.rule.timeout_sec
    if projected.rule.matcher is not None:
        item["matcher"] = projected.rule.matcher
    return item


def _build_copilot_handler(projected: ProjectedHookRule) -> dict[str, object]:
    handler = projected.rule.handler
    match handler:
        case CommandHook():
            return _build_copilot_command(projected, handler)
        case HttpHook():
            return _build_copilot_http(projected, handler)
        case PromptHook() | AgentHook():
            return {"type": "prompt", "prompt": handler.prompt}
        case PolicyHook():
            raise policy_hook_not_natively_projectable()
    assert_never(handler)


def build_copilot_hooks_payload(
    projected_rules: Sequence[ProjectedHookRule],
) -> dict[str, object]:
    """Build a Copilot `com.github.copilot/hooks.json` v1 payload matching derived schema."""
    by_event: dict[str, list[dict[str, object]]] = {}
    for proj in projected_rules:
        by_event.setdefault(proj.wire_event, []).append(_build_copilot_handler(proj))
    return {"version": 1, "hooks": {name: by_event[name] for name in sorted(by_event)}}


__all__ = [
    "attach_status_and_timeout",
    "build_claude_handler",
    "build_claude_hooks_payload",
    "build_codex_hooks_payload",
    "build_copilot_hooks_payload",
    "dump_pretty_json",
    "fold_command_string",
    "format_secret_dict",
    "format_secret_value",
    "matcher_groups_list",
]
