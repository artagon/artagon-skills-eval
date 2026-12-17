"""Unified hook trust gate, policy enforcement, and Claude exit-2 fail-closed shim."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

from artagon_agent_gen.domain.config.scope import ConfigScope
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.capabilities import UnsupportedHookCaps
from artagon_agent_gen.domain.harnesses.ids import HarnessId, HookTargetId
from artagon_agent_gen.domain.harnesses.profile import HarnessProfile
from artagon_agent_gen.domain.hooks._projector_checks import (
    build_exit2_fail_closed_shim,
    check_handler_and_caps,
    check_project_scope_secrets,
    check_user_config_shell_ban,
    extract_fail_policy,
    resolve_fail_policy_command,
)
from artagon_agent_gen.domain.hooks.events import require_hook_event_wire_name
from artagon_agent_gen.domain.hooks.models import (
    HookBundle,
    HookRule,
    HookTrustDecision,
    OperatorTrustContext,
    derive_rule_id,
)
from artagon_agent_gen.domain.hooks.policy import PolicyHook, policy_hook_not_natively_projectable
from artagon_agent_gen.domain.hooks.policy_routing import (
    PolicyRoute,
    PolicyRouting,
    route_policy_rule,
)
from artagon_agent_gen.domain.primitives import KebabSlug, Sha256Hex

_HOOK_TARGET_LOOKUP: Final[Mapping[HarnessId, HookTargetId]] = MappingProxyType(
    {
        HarnessId.CLAUDE: HarnessId.CLAUDE,
        HarnessId.CODEX: HarnessId.CODEX,
        HarnessId.COPILOT: HarnessId.COPILOT,
        HarnessId.ANTIGRAVITY: HarnessId.ANTIGRAVITY,
        HarnessId.KIMI: HarnessId.KIMI,
        HarnessId.GROK: HarnessId.GROK,
    }
)


@dataclass(frozen=True, slots=True, kw_only=True)
class ProjectedHookRule:
    """Single target-projected hook rule with resolved wire event and optional shim."""

    wire_event: str
    rule: HookRule
    effective_command: str | None = None
    fail_closed_wrapped: bool = False
    policy_route: PolicyRoute | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ProjectedHooks:
    """Immutable result emitted by the unified project_hooks trust and policy gate."""

    harness: HarnessId
    scope: ConfigScope
    trust_decision: HookTrustDecision
    rules: tuple[ProjectedHookRule, ...] = ()
    warnings: tuple[str, ...] = ()


def _check_portable_and_supported(profile: HarnessProfile) -> HookTargetId:
    is_portable_banned = profile.harness_id is HarnessId.AGENT_SKILLS or (
        isinstance(profile.hooks, UnsupportedHookCaps) and profile.hooks.forbids_in_portable_bundle
    )
    if is_portable_banned:
        raise DomainError(
            "Hooks are unconditionally forbidden in portable Agent Skills bundles",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.PORTABLE_HOOKS_FORBIDDEN,
        )
    if isinstance(profile.hooks, UnsupportedHookCaps):
        raise DomainError(
            "Target harness does not support hooks",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )
    target = _HOOK_TARGET_LOOKUP.get(profile.harness_id)
    if target is None:
        raise DomainError(
            "Target harness is not an active hook projection target",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )
    return target


def _check_operator_trust(
    trust: OperatorTrustContext,
    *,
    bundle_name: KebabSlug | None,
    bundle_sha256: Sha256Hex | None,
) -> HookTrustDecision:
    decision = trust.evaluate_hook_trust(
        bundle_name=bundle_name,
        bundle_sha256=bundle_sha256,
    )
    if not decision.authorized:
        raise DomainError(
            decision.reason,
            exit_code=ExitCode.TRUST_DENIED,
            reason_code=ReasonCode.HOOK_TRUST_REQUIRED,
        )
    return decision


def _has_cwd_anchored_relative_glob(rule: HookRule) -> bool:
    if not isinstance(rule.handler, PolicyHook):
        return False
    return any(
        not pat.startswith("/") and pat != "**" and not pat.startswith("**/")
        for pat in rule.handler.path_globs
    )


def _route_if_policy(
    rule: HookRule,
    *,
    index: int,
    wire_event: str,
    target: HookTargetId,
    bundle_name: KebabSlug | None,
    routing: PolicyRouting | None,
) -> tuple[HookRule, PolicyRoute | None]:
    if not isinstance(rule.handler, PolicyHook):
        return rule, None
    if routing is None or bundle_name is None:
        raise policy_hook_not_natively_projectable()
    rule_id = str(derive_rule_id(bundle_name, index, rule))
    return route_policy_rule(
        rule, rule_id=rule_id, wire_event=wire_event, target=target, routing=routing
    )


def project_hooks(
    rules: Sequence[HookRule],
    *,
    bundle_name: KebabSlug | None,
    bundle_sha256: Sha256Hex | None,
    profile: HarnessProfile,
    scope: ConfigScope,
    trust: OperatorTrustContext,
    routing: PolicyRouting | None = None,
) -> ProjectedHooks:
    """Project HookRules through the single unified portable, trust, and fail-policy gate."""
    target = _check_portable_and_supported(profile)
    decision = _check_operator_trust(
        trust,
        bundle_name=bundle_name,
        bundle_sha256=bundle_sha256,
    )
    fail_policy = extract_fail_policy(profile.hooks)
    projected: list[ProjectedHookRule] = []
    warnings: list[str] = []
    if rules and fail_policy == "unverified_fail_open_risk":
        warnings.append("Target harness hook fail-closed semantics are unverified (fail-open risk)")
    warned_http_on_failure = False
    warned_relative_path_glob = False
    for index, source_rule in enumerate(rules):
        wire_event = require_hook_event_wire_name(source_rule.event, target)
        if not warned_relative_path_glob and _has_cwd_anchored_relative_glob(source_rule):
            warnings.append(
                "Relative path_globs without a leading '**/' depend on payload cwd: they can "
                "miss protected files after cd into an '--add-dir' directory and can over-block "
                "when a parent directory shares the first segment name; prefer absolute or '**/' patterns"
            )
            warned_relative_path_glob = True
        rule, route = _route_if_policy(
            source_rule,
            index=index,
            wire_event=wire_event,
            target=target,
            bundle_name=bundle_name,
            routing=routing,
        )
        if route is not None and route.on_failure_block and not warned_http_on_failure:
            warnings.append(
                "HTTP fail-closed hooks emit onFailure='block', which requires Claude Code >= "
                "2.1.295; use --fast-server for older clients"
            )
            warned_http_on_failure = True
        check_project_scope_secrets(rule.handler, scope)
        check_user_config_shell_ban(rule.handler, profile.hooks)
        check_handler_and_caps(rule, wire_event, profile.hooks)
        bound_exe = route.dispatch_executable if route is not None else None
        effective_command, wrapped = resolve_fail_policy_command(
            rule, fail_policy, executable=bound_exe
        )
        projected.append(
            ProjectedHookRule(
                wire_event=wire_event,
                rule=rule,
                effective_command=effective_command,
                fail_closed_wrapped=wrapped,
                policy_route=route,
            )
        )
    return ProjectedHooks(
        harness=profile.harness_id,
        scope=scope,
        trust_decision=decision,
        rules=tuple(projected),
        warnings=tuple(warnings),
    )


def project_hook_bundle(
    bundle: HookBundle,
    *,
    bundle_sha256: Sha256Hex | None,
    profile: HarnessProfile,
    scope: ConfigScope,
    trust: OperatorTrustContext,
    routing: PolicyRouting | None = None,
) -> ProjectedHooks:
    """Convenience wrapper projecting a HookBundle through project_hooks."""
    return project_hooks(
        bundle.rules,
        bundle_name=bundle.name,
        bundle_sha256=bundle_sha256,
        profile=profile,
        scope=scope,
        trust=trust,
        routing=routing,
    )


__all__ = [
    "ProjectedHookRule",
    "ProjectedHooks",
    "build_exit2_fail_closed_shim",
    "project_hook_bundle",
    "project_hooks",
]
