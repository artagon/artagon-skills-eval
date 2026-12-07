"""Billing guards, protocol preflight, and read-only harness capability probes."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Annotated, Final, Literal

import typer
from expression import Error, Ok
from rpds import HashTrieMap

from artagon_eval_core.cli.cmd_campaign import (
    ManifestOption,
    OverridesOption,
    ProtocolPolicy,
    auth_subjects,
    load_draft,
    preflight_result,
    protocol_path,
)
from artagon_eval_core.cli.overlays import OverlayTarget, load_capability
from artagon_eval_core.cli.services import (
    CliServices,
    ConfigDir,
    RepoRoot,
    billing_check,
    complete,
    get_runtime_context,
    invalid,
    load_overlays,
    standalone_app,
    target_for,
)
from artagon_eval_core.domain.auth import ApiKeyAuth
from artagon_eval_core.domain.billing import is_metered_env_var
from artagon_eval_core.domain.capability import HarnessCapability
from artagon_eval_core.domain.errors import (
    CredentialUnavailableError,
    EvalResult,
)
from artagon_eval_core.domain.model_spec import parse_catalog_harness
from artagon_eval_core.domain.primitives import (
    CatalogHarnessName,
    static_redacted_literal,
)
from artagon_eval_core.domain.protocol import DraftProtocol
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_core.ports.effects import SubprocessRequest, SubprocessResult

_HARNESSES: Final[tuple[CatalogHarnessName, ...]] = ("claude", "codex", "agy", "copilot", "grok")


class AuthStatus(FrozenModel):
    auth_mode: Literal["subscription", "api_key"]
    checked_harnesses: tuple[str, ...] = ()


class HarnessProbe(FrozenModel):
    harness: CatalogHarnessName
    required_flags: tuple[str, ...]


class ProbeStatus(FrozenModel):
    probes: tuple[HarnessProbe, ...]


def _check_credentials(
    draft: DraftProtocol,
    services: CliServices,
    *,
    allow_api_keys: bool,
) -> EvalResult[AuthStatus]:
    checked = draft.check_gates(allow_api_keys=allow_api_keys, allow_host_pin=True)
    if isinstance(checked, Error):
        return Error(checked.error)
    keyring = services.keyring
    if keyring is None:
        return Error(
            CredentialUnavailableError(
                reason_code="keyring_unavailable",
                message=static_redacted_literal(
                    "Credential verification requires an isolated keyring"
                ),
            )
        )
    subjects = auth_subjects(draft)
    for harness, spec in subjects:
        proof = (
            keyring.resolve_api_key(spec.api_key_ref).map(lambda _: None)
            if isinstance(spec, ApiKeyAuth)
            else keyring.check_subscription_store_separation(harness).map(lambda _: None)
        )
        if isinstance(proof, Error):
            return Error(proof.error)
    return Ok(
        AuthStatus(
            auth_mode="api_key" if draft.uses_api_keys() else "subscription",
            checked_harnesses=tuple(sorted({harness for harness, _ in subjects})),
        )
    )


def auth(
    ctx: typer.Context,
    auth_action: Annotated[str, typer.Argument()] = "status",
    manifest: ManifestOption = None,
    allow_api_keys: bool = False,
    subscription_only: bool = False,
) -> None:
    """Check billing policy and optionally verify isolated credentials."""
    runtime = get_runtime_context(ctx)
    services = runtime.services
    if auth_action not in ("status", "check"):
        complete(runtime, "auth", Error(invalid("invalid_auth_action")))
    gate = billing_check(
        services,
        subscription_only=subscription_only,
        allow_api_keys=allow_api_keys,
        subscription=subscription_only or not allow_api_keys,
    )
    if auth_action == "status":
        mode: Literal["subscription", "api_key"] = "api_key" if allow_api_keys else "subscription"
        complete(runtime, "auth", gate.map(lambda _: AuthStatus(auth_mode=mode)))
    if manifest is None:
        complete(runtime, "auth", Error(invalid("missing_manifest_arg")))
    if isinstance(gate, Error):
        complete(runtime, "auth", gate)

    def check(draft: DraftProtocol) -> EvalResult[AuthStatus]:
        allowed = billing_check(
            services,
            subscription_only=subscription_only,
            allow_api_keys=allow_api_keys,
            subscription=any(spec.auth_mode == "subscription" for _, spec in auth_subjects(draft)),
        )
        return allowed.bind(
            lambda _: _check_credentials(draft, services, allow_api_keys=allow_api_keys)
        )

    complete(runtime, "auth", load_draft(protocol_path(runtime.target, manifest)).bind(check))


def preflight(
    ctx: typer.Context,
    manifest: ManifestOption = None,
    allow_api_keys: bool = False,
    allow_env_only_billing: bool = False,
    allow_live_mcp: bool = False,
    allow_host_pin: bool = False,
    subscription_only: bool = False,
    run_canaries: bool = False,
    base_dir: Annotated[Path | None, typer.Option("--base-dir")] = None,
    arm_override: OverridesOption = None,
    repo_root: RepoRoot = None,
    config_dir: ConfigDir = None,
) -> None:
    """Validate protocol, billing, and external configuration readiness."""
    runtime = get_runtime_context(ctx)
    services = runtime.services
    target = target_for(runtime, repo_root, config_dir, work_dir=base_dir)
    policy = ProtocolPolicy(
        allow_api_keys=allow_api_keys,
        allow_live_mcp=allow_live_mcp,
        allow_host_pin=allow_host_pin,
        subscription_only=subscription_only,
        arm_overrides=tuple(arm_override or ()),
    )
    gate = billing_check(
        services,
        subscription_only=subscription_only,
        subscription=not allow_api_keys,
        allow_api_keys=allow_api_keys or (subscription_only and allow_env_only_billing),
    )
    complete(
        runtime,
        "preflight",
        gate.bind(
            lambda _: load_overlays(target, services).bind(
                lambda config: preflight_result(
                    target, manifest, config, services, policy, run_canaries=run_canaries
                )
            )
        ),
    )


def _probe_output(result: SubprocessResult) -> EvalResult[str]:
    if result.timed_out or result.returncode:
        return Error(invalid("probe_failed"))
    return Ok(result.stdout + result.stderr)


def _run_probe(
    argv: tuple[str, ...], target: OverlayTarget, services: CliServices
) -> EvalResult[str]:
    env = HashTrieMap(
        (key, val) for key, val in services.env().items() if not is_metered_env_var(key)
    )
    port = services.subprocess
    if port is not None:
        request = SubprocessRequest(argv=argv, cwd=target.repo_root, env=env, timeout_seconds=10.0)
        return port.run(request).bind(_probe_output)
    try:
        result = subprocess.run(  # noqa: S603 - fixed flags and explicit or located executable
            argv,
            capture_output=True,
            text=True,
            errors="replace",
            cwd=target.repo_root,
            env=dict(env.items()),
            timeout=10,
            check=False,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return Error(invalid("probe_failed"))
    return (
        Ok(result.stdout + result.stderr)
        if not result.returncode
        else Error(invalid("probe_failed"))
    )


def _probe_one(
    cap: HarnessCapability,
    binary: Path | None,
    target: OverlayTarget,
    services: CliServices,
) -> EvalResult[HarnessProbe]:
    if binary is None and services.subprocess is not None:
        return services.subprocess.which(cap.binary_name, path_env=services.env().get("PATH")).bind(
            lambda path: _probe_path(cap, path, target, services)
        )
    path = (
        str(binary)
        if binary is not None
        else shutil.which(cap.binary_name, path=services.env().get("PATH"))
    )
    if path is None:
        return Error(invalid("probe_binary_missing"))
    return _probe_path(cap, Path(path), target, services)


def _probe_path(
    cap: HarnessCapability,
    path: Path,
    target: OverlayTarget,
    services: CliServices,
) -> EvalResult[HarnessProbe]:
    executable = str(path.absolute())
    required = cap.headless.required_probe_flags
    return _run_probe((executable, "--version"), target, services).bind(
        lambda _: _run_probe(
            (executable, *cap.headless.subcommand, "--help"), target, services
        ).bind(
            lambda help_text: (
                Ok(HarnessProbe(harness=cap.harness, required_flags=required))
                if all(flag in help_text for flag in required)
                else Error(invalid("probe_capability_mismatch"))
            )
        )
    )


def probe(
    ctx: typer.Context,
    harness: Annotated[str | None, typer.Option("--harness")] = None,
    binary: Annotated[Path | None, typer.Option("--binary")] = None,
) -> None:
    """Probe packaged vendor CLI version and help capabilities."""
    runtime = get_runtime_context(ctx)
    if binary is not None and harness is None:
        complete(runtime, "probe", Error(invalid("probe_binary_requires_harness")))
    names = (
        parse_catalog_harness(harness).map(lambda name: (name,))
        if harness is not None
        else Ok(_HARNESSES)
    )
    if isinstance(names, Error):
        complete(runtime, "probe", Error(names.error))
    probes: list[HarnessProbe] = []
    for name in names.ok:
        result = load_capability(name).bind(
            lambda cap: _probe_one(cap, binary, runtime.target, runtime.services)
        )
        if isinstance(result, Error):
            complete(runtime, "probe", Error(result.error))
        probes.append(result.ok)
    complete(runtime, "probe", Ok(ProbeStatus(probes=tuple(probes))))


def register_auth_commands(app: typer.Typer) -> None:
    for command in (auth, preflight, probe):
        _ = app.command()(command)


def create_auth_app() -> typer.Typer:
    return standalone_app(register_auth_commands)
