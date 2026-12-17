"""Pure rewrite of ``kind: policy`` rules into native harness handlers that call the Rust server.

* ``http`` mode (default, Claude only): ``type: http`` POST to
  ``<scheme>://127.0.0.1:<port>/v1/claude/<wire_event>/<rule_id>`` with a bearer token
  taken from ``$AGENT_GEN_HOOK_TOKEN`` and ``onFailure: block`` for ``fail_closed`` rules.
* ``dispatch`` mode (``--fast-server``): a ``command`` hook running
  ``agent-gen-hook-dispatch`` over the UDS fast path, for any command-capable harness.

The rewritten rule then flows through the unchanged v2.1.0 checks, so
``fail_closed: true`` stays Claude-only (others fail with ``3/fail_closed_unsupported``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import HarnessId, HookTargetId
from artagon_agent_gen.domain.hooks.models import CommandHook, HookRule, HttpHook
from artagon_agent_gen.domain.hooks.policy import PolicyHook
from artagon_agent_gen.domain.hooks.policy_ir import policy_deadline_ms, policy_harness_timeout_sec

HOOK_BEARER_ENV_VAR: Final = "AGENT_GEN_HOOK_TOKEN"
#: Matches the Rust ``agent-gen-hooks serve --transport https`` default bind (127.0.0.1:8735).
DEFAULT_HOOK_SERVER_PORT: Final = 8735
DEFAULT_DISPATCH_COMMAND: Final = "agent-gen-hook-dispatch"

type PolicyRoutingMode = Literal["http", "dispatch"]


@dataclass(frozen=True, slots=True, kw_only=True)
class PolicyRouting:
    """Operator-selected routing of policy rules to the Rust hook server."""

    mode: PolicyRoutingMode = "http"
    port: int = DEFAULT_HOOK_SERVER_PORT
    allow_loopback_http: bool = False
    dispatch_command: str = DEFAULT_DISPATCH_COMMAND

    def __post_init__(self) -> None:
        if isinstance(self.port, bool) or not 1 <= self.port <= 65_535:
            raise ValueError("Hook server port must be in 1..65535")


@dataclass(frozen=True, slots=True, kw_only=True)
class PolicyRoute:
    """Emission metadata attached to a projected policy rule."""

    rule_id: str
    bearer_env: str | None = None
    on_failure_block: bool = False
    dispatch_executable: str | None = None


def _policy_violation(message: str) -> DomainError:
    return DomainError(message, exit_code=ExitCode.POLICY, reason_code=ReasonCode.POLICY_VIOLATION)


def _http_route(
    rule: HookRule, *, rule_id: str, wire_event: str, routing: PolicyRouting
) -> tuple[HookRule, PolicyRoute]:
    scheme = "http" if routing.allow_loopback_http else "https"
    url = f"{scheme}://127.0.0.1:{routing.port}/v1/claude/{wire_event}/{rule_id}"
    handler = HttpHook.model_validate(
        {
            "kind": "http",
            "url": url,
            "allowedEnvVars": (HOOK_BEARER_ENV_VAR,),
            "statusMessage": _status(rule),
        }
    )
    rewritten = rule.evolve(
        handler=handler,
        fail_closed=False,
        timeout_sec=policy_harness_timeout_sec(rule),
    )
    route = PolicyRoute(
        rule_id=rule_id, bearer_env=HOOK_BEARER_ENV_VAR, on_failure_block=rule.fail_closed
    )
    return rewritten, route


def _dispatch_route(
    rule: HookRule,
    *,
    rule_id: str,
    wire_event: str,
    target: HookTargetId,
    routing: PolicyRouting,
) -> tuple[HookRule, PolicyRoute]:
    deadline = str(policy_deadline_ms(rule))
    args = ["--harness", target.value, "--event", wire_event, "--rule-id", rule_id]
    args += ["--deadline-ms", deadline]
    if rule.fail_closed:
        args.append("--fail-closed")
    handler = CommandHook.model_validate(
        {
            "kind": "command",
            "command": DEFAULT_DISPATCH_COMMAND,
            "args": tuple(args),
            "statusMessage": _status(rule),
        }
    )
    rewritten = rule.evolve(handler=handler, timeout_sec=policy_harness_timeout_sec(rule))
    bound_exe = (
        routing.dispatch_command if routing.dispatch_command != DEFAULT_DISPATCH_COMMAND else None
    )
    return rewritten, PolicyRoute(rule_id=rule_id, dispatch_executable=bound_exe)


def _status(rule: HookRule) -> str | None:
    handler = rule.handler
    return handler.status_message if isinstance(handler, PolicyHook) else None


def route_policy_rule(
    rule: HookRule,
    *,
    rule_id: str,
    wire_event: str,
    target: HookTargetId,
    routing: PolicyRouting,
) -> tuple[HookRule, PolicyRoute]:
    """Rewrite one policy rule into the native handler for ``target`` under ``routing``."""
    if routing.mode == "dispatch":
        return _dispatch_route(
            rule, rule_id=rule_id, wire_event=wire_event, target=target, routing=routing
        )
    if target is not HarnessId.CLAUDE:
        raise _policy_violation(
            "Policy hooks for non-Claude harnesses require --fast-server (UDS dispatch)"
        )
    return _http_route(rule, rule_id=rule_id, wire_event=wire_event, routing=routing)


__all__ = [
    "DEFAULT_DISPATCH_COMMAND",
    "DEFAULT_HOOK_SERVER_PORT",
    "HOOK_BEARER_ENV_VAR",
    "PolicyRoute",
    "PolicyRouting",
    "PolicyRoutingMode",
    "route_policy_rule",
]
