"""Project explicitly selected subscription credentials into tool-free inference only."""

from __future__ import annotations

import platform
from collections.abc import Callable

from expression import Error

from artagon_eval_core.domain.errors import CredentialUnavailableError, EvalResult
from artagon_eval_core.domain.primitives import HarnessName, static_redacted_literal
from artagon_eval_core.domain.types import PersistentMap
from artagon_eval_core.plugins.contracts import AdapterRuntimeDeps
from artagon_eval_core.ports.effects import KeyringProjectionSpec
from artagon_eval_evoskill._common import tamper


def _missing() -> CredentialUnavailableError:
    return CredentialUnavailableError(
        reason_code="subscription_unavailable",
        message=static_redacted_literal(
            "A dedicated evaluation subscription credential is required"
        ),
    )


def _agy[T](
    deps: AdapterRuntimeDeps,
    env: PersistentMap[str, str],
    run: Callable[[PersistentMap[str, str]], EvalResult[T]],
) -> EvalResult[T]:
    if platform.system() != "Linux":
        return Error(_missing())
    spec = KeyringProjectionSpec(auth_mode="subscription", harness="agy", require_dbus_proxy=True)
    with deps.keyring.project_trial_keyring(spec) as lease:
        if isinstance(lease, Error):
            return Error(lease.error)
        address = lease.ok.projected_env.get("DBUS_SESSION_BUS_ADDRESS", "")
        if not address.startswith("unix:path=/") or lease.ok.dbus_proxy_pid.is_none():
            return Error(tamper("subscription_proxy_unavailable"))
        return run(env.insert("DBUS_SESSION_BUS_ADDRESS", address))


def with_subscription[T](
    harness: HarnessName,
    deps: AdapterRuntimeDeps,
    ambient: PersistentMap[str, str],
    isolated: PersistentMap[str, str],
    run: Callable[[PersistentMap[str, str]], EvalResult[T]],
) -> EvalResult[T]:
    separated = deps.keyring.check_subscription_store_separation(harness)
    if isinstance(separated, Error):
        return Error(separated.error)
    if separated.ok != "separated":
        return Error(tamper("metered_keyring_accessible"))
    if harness == "agy":
        return _agy(deps, isolated, run)
    if harness == "claude":
        source, dest = "CLAUDE_EVAL_OAUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN"
    elif harness == "copilot":
        source, dest = "COPILOT_EVAL_GITHUB_TOKEN", "COPILOT_GITHUB_TOKEN"
    else:
        return Error(tamper("unverified_tool_free_profile"))
    credential = ambient.get(source, "")
    if not credential or "\0" in credential:
        return Error(_missing())
    deps.scrubber.register_exact_secrets((credential,))
    return run(isolated.insert(dest, credential))
