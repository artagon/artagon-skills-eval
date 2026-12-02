"""Production composition root wiring `CliServices` to shell, store, and plugin ports."""

from __future__ import annotations

import os
import platform
from collections.abc import Mapping
from pathlib import Path

from expression import Error, Ok

from artagon_eval_core.cli.overlays import OverlayTarget
from artagon_eval_core.cli.services import CliServices
from artagon_eval_core.cli.wiring_campaign import CampaignDeps, LiveCampaignService
from artagon_eval_core.cli.wiring_trace import LiveTraceService, TraceDeps
from artagon_eval_core.domain.auth import ApiKeyAuth, AuthConfig, SubscriptionAuth
from artagon_eval_core.domain.billing import enforce_subscription_no_metered_env
from artagon_eval_core.domain.errors import CredentialUnavailableError, EvalResult
from artagon_eval_core.domain.primitives import HarnessName, static_redacted_literal
from artagon_eval_core.domain.protocol import ResolvedProtocol
from artagon_eval_core.plugins.registry import PluginRegistry
from artagon_eval_core.ports.effects import (
    ClockPort,
    FilesystemPort,
    KeyringPort,
    SecretScrubberPort,
    SubprocessPort,
)
from artagon_eval_core.shell.catalog_loader import load_capability, load_keychain_services
from artagon_eval_core.shell.custody_fs import PosixFilesystemPort, tamper
from artagon_eval_core.shell.keyring import PosixKeyringPort
from artagon_eval_core.shell.materializer_auth import AuthProbe, preflight_subscription_auth
from artagon_eval_core.shell.trial_subprocess import PosixSubprocessPort, SystemClockPort

__all__ = [
    "LiveCampaignService",
    "LivePreflightService",
    "LiveTraceService",
    "build_live_services",
]


class LivePreflightService:
    """Concrete `PreflightService` checking arm capabilities and isolated auth."""

    def __init__(
        self,
        *,
        keyring: KeyringPort | None,
        env: Mapping[str, str],
        system_name: str,
        operator_home: Path,
    ) -> None:
        self._keyring = keyring
        self._env = env
        self._system_name = system_name
        self._operator_home = operator_home

    def _read_eval_token(self, token_name: str) -> EvalResult[str]:
        if isinstance(self._keyring, PosixKeyringPort):
            return self._keyring.read_eval_token(token_name)
        return Error(tamper("eval_token_unavailable"))

    def _check_subject(
        self, harness: HarnessName, auth: AuthConfig, probe: AuthProbe
    ) -> EvalResult[None]:
        match auth:
            case ApiKeyAuth():
                if self._keyring is None:
                    return Error(
                        CredentialUnavailableError(
                            reason_code="keyring_unavailable",
                            message=static_redacted_literal("Isolated keyring is unavailable"),
                        )
                    )
                return self._keyring.resolve_api_key(auth.api_key_ref).map(lambda _: None)
            case SubscriptionAuth():
                sep = (
                    self._keyring.check_subscription_store_separation(harness).map(lambda _: None)
                    if self._keyring is not None
                    else Ok(None)
                )
                return sep.bind(
                    lambda _: preflight_subscription_auth(harness, probe).map(lambda _: None)
                )

    def _check_one(
        self, harness: HarnessName, auth: AuthConfig, probe: AuthProbe
    ) -> EvalResult[None]:
        return load_capability(harness).bind(lambda _: self._check_subject(harness, auth, probe))

    def check(
        self, protocol: ResolvedProtocol, target: OverlayTarget, *, run_canaries: bool
    ) -> EvalResult[None]:
        """Verify capabilities, isolated credentials, and optional billing canaries."""
        del target
        probe = AuthProbe(
            env=self._env,
            system_name=self._system_name,
            operator_home=self._operator_home,
            read_eval_token=self._read_eval_token,
        )
        subjects: tuple[tuple[HarnessName, AuthConfig], ...] = (
            *((arm.spec.harness, arm.spec.auth) for arm in protocol.arms),
            *((member.harness, member.auth) for member in protocol.judge.members()),
        )
        for harness, auth in subjects:
            checked = self._check_one(harness, auth, probe)
            if isinstance(checked, Error):
                return Error(checked.error)
        if run_canaries and any(isinstance(auth, SubscriptionAuth) for _, auth in subjects):
            return enforce_subscription_no_metered_env(self._env)
        return Ok(None)


def build_live_services(
    *,
    scrubber: SecretScrubberPort,
    env: Mapping[str, str] | None = None,
    system_name: str | None = None,
    runner: SubprocessPort | None = None,
    fs: FilesystemPort | None = None,
    clock: ClockPort | None = None,
    registry: PluginRegistry | None = None,
) -> CliServices:
    """Assemble production `CliServices` connecting shell, store, and plugin registry."""
    effective_env: Mapping[str, str] = os.environ if env is None else env
    effective_sys = platform.system() if system_name is None else system_name
    effective_runner = PosixSubprocessPort() if runner is None else runner
    effective_fs = PosixFilesystemPort() if fs is None else fs
    effective_clock = SystemClockPort() if clock is None else clock
    effective_registry = PluginRegistry() if registry is None else registry
    operator_home = Path(effective_env.get("HOME", "") or str(Path.home()))
    kc = load_keychain_services()
    keyring: KeyringPort | None = (
        PosixKeyringPort(effective_runner, kc.ok, env=effective_env, system_name=effective_sys)
        if isinstance(kc, Ok)
        else None
    )
    return CliServices(
        campaign=LiveCampaignService(
            CampaignDeps(
                fs=effective_fs,
                runner=effective_runner,
                clock=effective_clock,
                scrubber=scrubber,
                keyring=keyring,
                env=effective_env,
                system_name=effective_sys,
                operator_home=operator_home,
            )
        ),
        trace=LiveTraceService(
            TraceDeps(
                scrubber=scrubber,
                registry=effective_registry,
                fs=effective_fs,
                runner=effective_runner,
                keyring=keyring,
                clock=effective_clock,
                env=effective_env,
            )
        ),
        preflight=LivePreflightService(
            keyring=keyring,
            env=effective_env,
            system_name=effective_sys,
            operator_home=operator_home,
        ),
        keyring=keyring,
        subprocess=effective_runner,
        clock=effective_clock,
        registry=effective_registry,
        environment=effective_env,
    )
