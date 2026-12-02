"""Concrete read-only `KeyringPort`: lookup verbs only, never store, delete, or unlock.

Secrets are read with `security find-generic-password -w`, `secret-tool lookup`, or
`pass show`. A secret value leaves this module only inside `EvalResult[str]`; it is never
logged, placed in an error, or written to disk here.
"""

from __future__ import annotations

from collections.abc import Generator, Mapping
from contextlib import contextmanager
from pathlib import Path
from types import MappingProxyType
from typing import Final, Literal

from expression import NOTHING, Error, Ok, Option, Some
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import (
    CredentialUnavailableError,
    EvalError,
    EvalResult,
    SchemaUsageError,
)
from artagon_eval_core.domain.primitives import HarnessName, NonEmptyStr, static_redacted_literal
from artagon_eval_core.ports.effects import (
    KeyringPort,
    KeyringProjectionLease,
    KeyringProjectionSpec,
    SubprocessPort,
    SubprocessRequest,
    SubprocessResult,
)
from artagon_eval_core.shell.catalog_loader import KeychainServices
from artagon_eval_core.shell.keyring_dbus import ProxySpawner, dbus_proxy_lease, spawn_proxy

__all__ = [
    "Backend",
    "PosixKeyringPort",
    "service_aliases",
    "service_candidates_for_env",
    "service_for_env",
]

Backend = Literal["security", "secret-tool", "pass"]
StoreSeparation = Literal["separated", "env_only"]

_BACKENDS: Final[Mapping[str, Backend]] = MappingProxyType(
    {"security": "security", "secret-tool": "secret-tool", "pass": "pass"}
)
_STORE_BACKENDS: Final[frozenset[Backend]] = frozenset({"security", "secret-tool"})
_LOOKUP_TIMEOUT_SECONDS: Final[float] = 5.0
_LOOKUP_ENV_KEYS: Final[tuple[str, ...]] = (
    "PATH",
    "HOME",
    "USER",
    "LANG",
    "DBUS_SESSION_BUS_ADDRESS",
    "PASSWORD_STORE_DIR",
)
_API_KEY_ENV: Final[Mapping[str, str]] = MappingProxyType(
    {"KEYCHAIN_DISABLE": "1", "DBUS_SESSION_BUS_ADDRESS": ""}
)


def _credential(reason_code: str) -> EvalError:
    return CredentialUnavailableError(
        reason_code=reason_code,
        message=static_redacted_literal("Credential is not available from the keyring"),
    )


def service_for_env(services: KeychainServices, env_name: str) -> Option[str]:
    """Keychain service name mapped to an environment variable name."""
    found = services.env_to_service.get(env_name)
    return Some(found) if found else NOTHING


def service_aliases(services: KeychainServices, service: str) -> tuple[str, ...]:
    """Every service name that may hold the same secret; the service itself when unmapped."""
    return services.service_aliases.get(service) or (service,)


def service_candidates_for_env(
    services: KeychainServices, env_name: str, explicit_service: Option[str] = NOTHING
) -> tuple[str, ...]:
    """Ordered, de-duplicated lookup names: explicit service, mapped service, then env name."""
    roots = (*explicit_service.to_seq(), *service_for_env(services, env_name).to_seq(), env_name)
    expanded = (alias for root in roots if root for alias in service_aliases(services, root))
    return tuple(dict.fromkeys(expanded))


def _lookup_argvs(
    backend: Backend, binary: str, service: str, account: str
) -> tuple[tuple[str, ...], ...]:
    """Read-only lookup argv variants, account-qualified first."""
    with_account: tuple[str, ...]
    plain: tuple[str, ...]
    match backend:
        case "security":
            with_account = (binary, "find-generic-password", "-a", account, "-s", service, "-w")
            plain = (binary, "find-generic-password", "-s", service, "-w")
        case "secret-tool":
            plain = (binary, "lookup", "service", service)
            with_account = (*plain, "account", account)
        case "pass":
            with_account = (binary, "show", f"artagon/{service}")
            plain = (binary, "show", service)
    return (with_account, plain) if account or backend == "pass" else (plain,)


def _secret_from(backend: Backend, result: SubprocessResult) -> Option[str]:
    if result.returncode != 0 or result.timed_out or not result.stdout.strip():
        return NOTHING
    if backend == "pass":
        return Some(result.stdout.splitlines()[0])
    return Some(result.stdout.rstrip("\r\n"))


class PosixKeyringPort(KeyringPort):
    """Keyring lookups through `SubprocessPort`; `env` and `system_name` are injected."""

    def __init__(
        self,
        runner: SubprocessPort,
        services: KeychainServices,
        *,
        env: Mapping[str, str],
        system_name: str,
        proxy_spawner: ProxySpawner = spawn_proxy,
    ) -> None:
        self._runner = runner
        self._services = services
        self._env = env
        self._system = system_name
        self._spawn = proxy_spawner
        self._lookup_env: HashTrieMap[str, str] = HashTrieMap(
            {key: env[key] for key in _LOOKUP_ENV_KEYS if env.get(key)}
        )

    def _which(self, name: str) -> EvalResult[Path]:
        return self._runner.which(name, path_env=self._env.get("PATH"))

    def _candidates(self) -> tuple[Backend, ...]:
        override = self._env.get("KEYCHAIN_BACKEND", "")
        if override:
            return tuple(b for b in (_BACKENDS.get(override),) if b is not None)
        if self._system == "Darwin":
            return ("security",)
        if self._system == "Linux":
            bus = self._env.get("DBUS_SESSION_BUS_ADDRESS", "")
            return ("secret-tool", "pass") if bus else ("pass",)
        return ()

    def resolve_backend(self) -> Option[tuple[Backend, str]]:
        """First usable backend and its resolved binary; `NOTHING` when keyring is disabled."""
        if self._env.get("KEYCHAIN_DISABLE") == "1":
            return NOTHING
        for name in self._candidates():
            found = self._which(name)
            if isinstance(found, Ok):
                return Some((name, str(found.ok)))
        return NOTHING

    def _lookup(self, backend: Backend, binary: str, service: str, account: str) -> Option[str]:
        for argv in _lookup_argvs(backend, binary, service, account):
            request = SubprocessRequest(
                argv=argv,
                cwd=Path("/"),
                env=self._lookup_env,
                timeout_seconds=_LOOKUP_TIMEOUT_SECONDS,
            )
            ran = self._runner.run(request).map(lambda result: _secret_from(backend, result))
            value = ran.default_value(NOTHING)
            if value.is_some():
                return value
        return NOTHING

    def _first_hit(self, names: tuple[str, ...]) -> EvalResult[str]:
        match self.resolve_backend():
            case Some((backend, binary)):
                account = self._env.get("USER", "")
                hits = (self._lookup(backend, binary, name, account) for name in names)
                hit = next((value for value in hits if value.is_some()), NOTHING)
                return hit.map(_ok_secret).default_value(Error(_credential("credential_missing")))
            case _:
                return Error(_credential("keyring_backend_unavailable"))

    def check_subscription_store_separation(
        self, harness: HarnessName
    ) -> EvalResult[StoreSeparation]:
        """`env_only` when a metered key is readable from the default unlocked store."""
        del harness  # Every metered harness service is checked, whichever harness runs.
        match self.resolve_backend():
            case Some((backend, binary)) if backend in _STORE_BACKENDS:
                account = "" if backend == "security" else self._env.get("USER", "")
                exposed = any(
                    self._lookup(backend, binary, service, account).is_some()
                    for service in self._services.metered_harness_services
                )
                state: StoreSeparation = "env_only" if exposed else "separated"
                return Ok(state)
            case _:
                separated: StoreSeparation = "separated"
                return Ok(separated)

    def resolve_api_key(self, api_key_ref: NonEmptyStr) -> EvalResult[str]:
        """Environment variable named by the ref wins; otherwise the mapped keyring services."""
        ambient = self._env.get(api_key_ref, "")
        if ambient:
            return Ok(ambient)
        return self._first_hit(service_candidates_for_env(self._services, api_key_ref))

    def read_eval_token(self, token_name: str) -> EvalResult[str]:
        """Read a dedicated eval subscription token such as `COPILOT_EVAL_GITHUB_TOKEN`."""
        entry = self._services.eval_subscription_tokens.get(token_name)
        if entry is None:
            return Error(
                SchemaUsageError(
                    reason_code="unknown_eval_token",
                    message=static_redacted_literal("Unknown eval subscription token name"),
                )
            )
        ambient = self._env.get(token_name, "")
        if ambient:
            return Ok(ambient)
        return self._first_hit(entry.aliases or (token_name,))

    @contextmanager
    def project_trial_keyring(
        self, spec: KeyringProjectionSpec
    ) -> Generator[EvalResult[KeyringProjectionLease]]:
        """API-key trials get keyring IPC disabled; Linux subscription trials get the proxy."""
        if spec.auth_mode == "api_key":
            yield Ok(KeyringProjectionLease(projected_env=HashTrieMap(_API_KEY_ENV)))
            return
        if self._system != "Linux" or not spec.require_dbus_proxy:
            yield Ok(KeyringProjectionLease(projected_env=HashTrieMap()))
            return
        with dbus_proxy_lease(env=self._env, which=self._which, spawn=self._spawn) as lease:
            yield lease


def _ok_secret(value: str) -> EvalResult[str]:
    return Ok(value)
