"""Pure trial environment construction, scrubbed env key derivation, and billing guard."""

from __future__ import annotations

import posixpath
from typing import assert_never

from expression import NOTHING, Error, Ok
from rpds import HashTrieMap

from artagon_eval_core.domain import auth as au, billing
from artagon_eval_core.domain.capability import HarnessCapability
from artagon_eval_core.domain.errors import BillingGuardError, EvalResult
from artagon_eval_core.domain.planner_models import (
    DEFAULT_PATH,
    IDENTITY_ENV_KEYS,
    TLS_ENV_KEYS,
    TrialPlanRequest,
)
from artagon_eval_core.domain.primitives import static_redacted_literal


def api_key_env(auth: au.ApiKeyAuth, capability: HarnessCapability) -> str:
    """Resolve the metered API-key environment variable name for an API-key trial."""
    return auth.api_key_env_var.default_value(capability.auth.api_key_env_var)


def _harness_env(
    request: TrialPlanRequest, capability: HarnessCapability
) -> tuple[tuple[str, str], ...]:
    otel = capability.otel
    exporter_path = posixpath.join(request.trace_dir, f"{capability.harness}-otel.jsonl")
    endpoint = request.otlp_endpoint if otel.delivery == "env_http" else NOTHING
    return (
        *((key, request.harness_home_dir) for key in capability.auth.harness_home_env.to_seq()),
        *otel.env_vars.items(),
        *((key, exporter_path) for key in otel.file_exporter_env.to_seq()),
        *(("OTEL_EXPORTER_OTLP_ENDPOINT", url) for url in endpoint.to_seq()),
    )


def build_spawn_env(
    request: TrialPlanRequest, capability: HarnessCapability
) -> HashTrieMap[str, str]:
    """Compose the deterministic isolated child environment map for a trial."""
    home, host = request.home_dir, request.host_env
    subscription = isinstance(request.auth, au.SubscriptionAuth)
    base = (
        ("HOME", home),
        ("ZDOTDIR", home),
        ("BASH_ENV", ""),
        ("ENV", ""),
        ("XDG_CONFIG_HOME", posixpath.join(home, ".config")),
        ("XDG_CACHE_HOME", posixpath.join(home, ".cache")),
        ("XDG_DATA_HOME", posixpath.join(home, ".local/share")),
        ("XDG_STATE_HOME", posixpath.join(home, ".local/state")),
        ("PATH", f"{request.shim_bin_dir}:{host.get('PATH', DEFAULT_PATH)}"),
        ("LANG", host.get("LANG", "en_US.UTF-8")),
        ("TERM", host.get("TERM", "dumb")),
        ("NO_COLOR", "1"),
        ("CI", "1"),
        ("GIT_TERMINAL_PROMPT", "0"),
        ("GIT_CONFIG_NOSYSTEM", "1"),
        ("GIT_CONFIG_GLOBAL", "/dev/null"),
        ("ARTHARNESS_TRIAL_ID", str(request.trial_id)),
        ("ARTHARNESS_TRIAL_ROOT", request.trial_root),
        ("ARTHARNESS_WORKSPACE_DIR", request.workspace_dir),
    )
    allowed = TLS_ENV_KEYS + (IDENTITY_ENV_KEYS if subscription else ())
    keyring = () if subscription else (("KEYCHAIN_DISABLE", "1"), ("DBUS_SESSION_BUS_ADDRESS", ""))
    passthrough = tuple((key, host[key]) for key in allowed if key in host)
    harness = _harness_env(request, capability)
    return HashTrieMap((*base, *passthrough, *keyring, *harness, *request.injected_env.items()))


def build_scrubbed_env_keys(
    request: TrialPlanRequest, capability: HarnessCapability
) -> tuple[str, ...]:
    """Return sorted environment variable names stripped from the child process."""
    cap, auth = capability.auth, request.auth
    declared = frozenset(cap.scrubbed_env_vars)
    match auth:
        case au.SubscriptionAuth():
            ambient = frozenset(
                name
                for name in request.host_env_names
                if billing.is_metered_env_var(name) or name.startswith(cap.metered_env_prefixes)
            )
            return tuple(
                sorted(declared | ambient | frozenset(billing.CORE_SUBSCRIPTION_SCRUB_VARS))
            )
        case au.ApiKeyAuth():
            kept = frozenset((api_key_env(auth, capability), *cap.provider_base_url_env.to_seq()))
            return tuple(sorted((declared | frozenset(cap.subscription_env_vars)) - kept))
    assert_never(auth)


def _keyring_guard(env: HashTrieMap[str, str]) -> EvalResult[None]:
    if env.get("KEYCHAIN_DISABLE") == "1" and env.get("DBUS_SESSION_BUS_ADDRESS") == "":
        return Ok(None)
    message = static_redacted_literal("API-key execution requires keyring IPC to be disabled")
    return Error(BillingGuardError(reason_code="canary_keyring_ipc_enabled", message=message))


def _metered_names(
    request: TrialPlanRequest, capability: HarnessCapability, env: HashTrieMap[str, str]
) -> tuple[str, ...]:
    """Sorted names (never values) of metered billing variables in the spawn or MCP env."""
    prefixes = capability.auth.metered_env_prefixes
    prefixed = (key for key, value in env.items() if value and key.startswith(prefixes))
    mcp = (key for server in request.mcp_servers for key in au.mcp_server_metered_env(server))
    return tuple(sorted(frozenset((*billing.detect_metered_billing_env(env), *prefixed, *mcp))))


def check_billing_guard(
    request: TrialPlanRequest, capability: HarnessCapability, env: HashTrieMap[str, str]
) -> EvalResult[None]:
    """Enforce subscription metered-env/argv separation and API-key keyring IPC isolation."""
    if isinstance(request.auth, au.ApiKeyAuth):
        return _keyring_guard(env)
    offending = _metered_names(request, capability, env)
    forbidden_argv = any(billing.is_forbidden_subscription_arg(arg) for arg in request.extra_args)
    if not offending and not forbidden_argv:
        return Ok(None)
    message = static_redacted_literal("Subscription execution forbids metered billing env or argv")
    reason = "canary_subscription_metered_env" if offending else "subscription_forbidden_argv"
    return Error(BillingGuardError(reason_code=reason, message=message, offending_vars=offending))
