"""Pure ``hook-policy/v1`` IR builder for ``kind: policy`` rules (Split A boundary).

The IR carries zero trust flags. Python serializes it deterministically in the
shell layer; Rust ``hook-policy`` deserializes it with ``deny_unknown_fields``.
"""

from __future__ import annotations

from typing import Final

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import ACTIVE_HOOK_TARGETS
from artagon_agent_gen.domain.hooks.events import HookEventRef, project_hook_event_wire_name
from artagon_agent_gen.domain.hooks.models import HookBundle, HookRule
from artagon_agent_gen.domain.hooks.policy import PolicyHook

IR_SCHEMA_VERSION: Final = "hook-policy/v1"
MAX_IR_RULES: Final = 256
DEFAULT_POLICY_HARNESS_TIMEOUT_SEC: Final = 5
MAX_POLICY_HARNESS_TIMEOUT_SEC: Final = 30
_DEADLINE_HEADROOM_MS: Final = 250
_MIN_TIMEOUT_MS: Final = 50


def _validation_error(message: str) -> DomainError:
    return DomainError(
        message,
        exit_code=ExitCode.VALIDATION,
        reason_code=ReasonCode.VALIDATION_FAILED,
    )


def policy_harness_timeout_sec(rule: HookRule) -> int:
    """Return the harness-side timeout (seconds) emitted for a policy rule."""
    timeout = rule.timeout_sec or DEFAULT_POLICY_HARNESS_TIMEOUT_SEC
    if timeout > MAX_POLICY_HARNESS_TIMEOUT_SEC:
        raise _validation_error("Policy hook timeout_sec must be <= 30 seconds")
    return timeout


def policy_deadline_ms(rule: HookRule) -> int:
    """Return the evaluation deadline, strictly below the harness timeout (50..30000 ms)."""
    budget = policy_harness_timeout_sec(rule) * 1000 - _DEADLINE_HEADROOM_MS
    return max(_MIN_TIMEOUT_MS, budget)


def _event_json(ref: HookEventRef) -> dict[str, object]:
    return {"kind": ref.kind, "event": ref.event.value}


def _wire_events(ref: HookEventRef) -> dict[str, object]:
    wire: dict[str, object] = {}
    for target in ACTIVE_HOOK_TARGETS:
        name = project_hook_event_wire_name(ref, target)
        if name is not None:
            wire[target.value] = name
    if not wire:
        raise _validation_error("Policy hook event is not supported by any hook target")
    return wire


def _policy_json(handler: PolicyHook) -> dict[str, object]:
    return {
        "action": handler.action,
        "reason": handler.reason,
        "tools": list(handler.tools),
        "command_regex": list(handler.command_regex),
        "path_globs": list(handler.path_globs),
        "prompt_regex": list(handler.prompt_regex),
        "scan_secrets": handler.scan_secrets,
        "scan_hidden_unicode": handler.scan_hidden_unicode,
        "hidden_unicode_severity": handler.hidden_unicode_severity,
    }


def _rule_json(rule_id: str, rule: HookRule, handler: PolicyHook) -> dict[str, object]:
    return {
        "rule_id": rule_id,
        "event": _event_json(rule.event),
        "wire_events": _wire_events(rule.event),
        "fail_closed": rule.fail_closed,
        "timeout_ms": policy_deadline_ms(rule),
        "matcher": rule.matcher,
        "policy": _policy_json(handler),
    }


def has_policy_rules(bundle: HookBundle) -> bool:
    """Return True iff the bundle declares at least one ``kind: policy`` rule."""
    return any(isinstance(rule.handler, PolicyHook) for rule in bundle.rules)


def build_policy_ir(bundle: HookBundle, *, generator_version: str) -> dict[str, object] | None:
    """Build the ``hook-policy/v1`` IR document, or None when no policy rules exist."""
    rules: list[dict[str, object]] = []
    for rule_id, rule in zip(bundle.effective_rule_ids(), bundle.rules, strict=True):
        if isinstance(rule.handler, PolicyHook):
            rules.append(_rule_json(str(rule_id), rule, rule.handler))
    if not rules:
        return None
    if len(rules) > MAX_IR_RULES:
        raise _validation_error("hook-policy/v1 IR supports at most 256 policy rules")
    return {
        "schema_version": IR_SCHEMA_VERSION,
        "bundle_name": str(bundle.name),
        "ir_generator_version": generator_version,
        "rules": rules,
    }


__all__ = [
    "DEFAULT_POLICY_HARNESS_TIMEOUT_SEC",
    "IR_SCHEMA_VERSION",
    "MAX_IR_RULES",
    "MAX_POLICY_HARNESS_TIMEOUT_SEC",
    "build_policy_ir",
    "has_policy_rules",
    "policy_deadline_ms",
    "policy_harness_timeout_sec",
]
