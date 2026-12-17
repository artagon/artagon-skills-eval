"""Pure validation checks and fail-policy helpers backing domain/hooks/projector.py."""

from __future__ import annotations

import shlex
from typing import Final

from artagon_agent_gen.domain.config.scope import ConfigScope, ProjectScope
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.capabilities import (
    HookCapabilities,
    HookFailPolicy,
    JsonGroupedHookCaps,
    JsonNamedGroupsHookCaps,
    JsonVersionedHookCaps,
    PluginSdkHookCaps,
    TomlArrayHookCaps,
)
from artagon_agent_gen.domain.hooks.models import CommandHook, HookHandler, HookRule, HttpHook
from artagon_agent_gen.domain.security.secrets import LiteralSecretValue

_USER_CONFIG_PREFIX: Final[str] = "${user_config."


def build_exit2_fail_closed_shim(
    handler: CommandHook,
    *,
    executable: str | None = None,
) -> str:
    """Wrap a CommandHook in a deterministic POSIX sh exit-2 fail-closed shim for Claude."""
    cmd_exe = executable if executable is not None else str(handler.command)
    if handler.args:
        invocation = " ".join(
            shlex.quote(part) for part in (cmd_exe, *(str(arg) for arg in handler.args))
        )
    else:
        invocation = shlex.quote(cmd_exe) if executable is not None else cmd_exe
    script = f'({invocation}); rc=$?; if [ "$rc" -ne 0 ]; then exit 2; fi'
    return f"sh -c {shlex.quote(script)}"


def check_project_scope_secrets(handler: HookHandler, scope: ConfigScope) -> None:
    """Reject LiteralSecretValue inside project-scoped CommandHook env or HttpHook headers."""
    if not isinstance(scope, ProjectScope):
        return
    if isinstance(handler, CommandHook) and any(
        isinstance(val, LiteralSecretValue) for val in handler.env.values()
    ):
        raise DomainError(
            "LiteralSecretValue is forbidden in project-scoped CommandHook env",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.LITERAL_SECRET_FORBIDDEN,
        )
    if isinstance(handler, HttpHook) and any(
        isinstance(val, LiteralSecretValue) for val in handler.headers.values()
    ):
        raise DomainError(
            "LiteralSecretValue is forbidden in project-scoped HttpHook headers",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.LITERAL_SECRET_FORBIDDEN,
        )


def check_user_config_shell_ban(handler: HookHandler, caps: HookCapabilities) -> None:
    """Reject ${user_config.*} interpolation inside shell commands when forbidden by target."""
    if not (isinstance(caps, JsonGroupedHookCaps) and caps.forbids_user_config_in_shell):
        return
    if not isinstance(handler, CommandHook):
        return
    tokens = (str(handler.command), *(str(arg) for arg in handler.args))
    if any(_USER_CONFIG_PREFIX in token for token in tokens):
        raise DomainError(
            "Target harness forbids ${user_config.*} interpolation in shell hook commands",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )


def _check_json_grouped_caps(
    rule: HookRule,
    wire_event: str,
    caps: JsonGroupedHookCaps,
) -> None:
    if rule.handler.kind not in caps.handler_types:
        raise DomainError(
            "Hook handler kind is not supported by target harness",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )
    if wire_event in caps.matcher_required_events and not rule.matcher:
        raise DomainError(
            "Target harness requires a matcher for this hook event",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )
    if wire_event in caps.matcher_forbidden_events and rule.matcher is not None:
        raise DomainError(
            "Target harness forbids a matcher on this hook event",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )


def _check_toml_caps(rule: HookRule, caps: TomlArrayHookCaps) -> None:
    if not isinstance(rule.handler, CommandHook):
        raise DomainError(
            "TOML array hooks support command handlers only",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )
    if rule.timeout_sec is not None and rule.timeout_sec > caps.max_timeout_sec:
        raise DomainError(
            "Hook timeout exceeds target harness maximum timeout",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )


def check_handler_and_caps(
    rule: HookRule,
    wire_event: str,
    caps: HookCapabilities,
) -> None:
    """Validate handler kind, matcher requirements, and timeout bounds against HookCapabilities."""
    if isinstance(caps, JsonGroupedHookCaps):
        _check_json_grouped_caps(rule, wire_event, caps)
    elif isinstance(caps, JsonVersionedHookCaps):
        if rule.handler.kind not in caps.handler_types:
            raise DomainError(
                "Hook handler kind is not supported by Copilot hooks",
                exit_code=ExitCode.POLICY,
                reason_code=ReasonCode.POLICY_VIOLATION,
            )
    elif isinstance(caps, TomlArrayHookCaps):
        _check_toml_caps(rule, caps)


def extract_fail_policy(caps: HookCapabilities) -> HookFailPolicy:
    """Extract the runtime fail-open/fail-closed policy from HookCapabilities."""
    if isinstance(
        caps,
        (
            JsonGroupedHookCaps,
            JsonVersionedHookCaps,
            JsonNamedGroupsHookCaps,
            TomlArrayHookCaps,
            PluginSdkHookCaps,
        ),
    ):
        return caps.fail_policy
    return "unverified_fail_open_risk"


def resolve_fail_policy_command(
    rule: HookRule,
    fail_policy: HookFailPolicy,
    *,
    executable: str | None = None,
) -> tuple[str | None, bool]:
    """Enforce fail_closed=True against target fail_policy, wrapping Claude commands."""
    base_cmd = (
        (executable if executable is not None else str(rule.handler.command))
        if isinstance(rule.handler, CommandHook)
        else None
    )
    if not rule.fail_closed or fail_policy == "fail_closed":
        return base_cmd, False
    if fail_policy == "fail_open_unless_exit_2":
        if isinstance(rule.handler, CommandHook):
            return build_exit2_fail_closed_shim(rule.handler, executable=executable), True
        raise DomainError(
            "Target harness cannot enforce fail_closed=True on non-command hook handlers",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.FAIL_CLOSED_UNSUPPORTED,
        )
    raise DomainError(
        "Target harness hook runtime cannot guarantee fail_closed=True enforcement",
        exit_code=ExitCode.POLICY,
        reason_code=ReasonCode.FAIL_CLOSED_UNSUPPORTED,
    )


__all__ = [
    "build_exit2_fail_closed_shim",
    "check_handler_and_caps",
    "check_project_scope_secrets",
    "check_user_config_shell_ban",
    "extract_fail_policy",
    "resolve_fail_policy_command",
]
