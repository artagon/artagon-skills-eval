"""Ephemeral read-only `xdg-dbus-proxy` lease for Linux Secret Service access (ADR-0009).

The proxy filter allows lookup and read calls only. It grants no `--talk`, unlock, create,
delete, or set rule, so a trial can read a secret but cannot change the operator keyring.
"""

from __future__ import annotations

import os
import secrets
import shutil
import stat
import subprocess
import time
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Final, Protocol

from expression import Error, Ok, Some
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import (
    CredentialUnavailableError,
    EvalResult,
    IsolationTamperError,
)
from artagon_eval_core.domain.primitives import static_redacted_literal
from artagon_eval_core.ports.effects import KeyringProjectionLease

__all__ = [
    "MAX_UNIX_SOCKET_BYTES",
    "READONLY_SECRET_SERVICE_CALL_RULES",
    "ProxyHandle",
    "ProxySpawner",
    "build_dbus_proxy_argv",
    "dbus_proxy_lease",
]

MAX_UNIX_SOCKET_BYTES: Final[int] = 99
_SECRETS: Final[str] = "org.freedesktop.secrets"
_ROOT: Final[str] = "/org/freedesktop/secrets"
READONLY_SECRET_SERVICE_CALL_RULES: Final[tuple[str, ...]] = (
    f"--call={_SECRETS}=org.freedesktop.Secret.Service.OpenSession@{_ROOT}",
    f"--call={_SECRETS}=org.freedesktop.Secret.Service.ReadAlias@{_ROOT}",
    f"--call={_SECRETS}=org.freedesktop.Secret.Service.SearchItems@{_ROOT}",
    f"--call={_SECRETS}=org.freedesktop.Secret.Service.GetSecrets@{_ROOT}",
    f"--call={_SECRETS}=org.freedesktop.Secret.Item.GetSecret@{_ROOT}/*",
    f"--call={_SECRETS}=org.freedesktop.DBus.Properties.Get@{_ROOT}",
    f"--call={_SECRETS}=org.freedesktop.DBus.Properties.GetAll@{_ROOT}",
    f"--call={_SECRETS}=org.freedesktop.DBus.Properties.Get@{_ROOT}/*",
    f"--call={_SECRETS}=org.freedesktop.DBus.Properties.GetAll@{_ROOT}/*",
)
_READY_TIMEOUT_SECONDS: Final[float] = 3.0
_READY_POLL_SECONDS: Final[float] = 0.02
_STOP_GRACE_SECONDS: Final[float] = 2.0


class ProxyHandle(Protocol):
    """Structural subset of `subprocess.Popen` used to supervise the proxy."""

    @property
    def pid(self) -> int: ...

    def poll(self) -> int | None: ...

    def terminate(self) -> None: ...

    def kill(self) -> None: ...

    def wait(self, timeout: float | None = None) -> int: ...


type ProxySpawner = Callable[[tuple[str, ...], Mapping[str, str]], ProxyHandle]
type Which = Callable[[str], EvalResult[Path]]


def _tamper[T](reason_code: str) -> EvalResult[T]:
    return Error(
        IsolationTamperError(
            reason_code=reason_code,
            message=static_redacted_literal("Read-only D-Bus keyring proxy could not be set up"),
        )
    )


def build_dbus_proxy_argv(binary: str, upstream_bus: str, socket_path: Path) -> tuple[str, ...]:
    """Filtering proxy argv: upstream bus, trial socket, and the read-only call rules."""
    return (
        binary,
        upstream_bus,
        str(socket_path),
        "--filter",
        *READONLY_SECRET_SERVICE_CALL_RULES,
    )


def spawn_proxy(argv: tuple[str, ...], env: Mapping[str, str]) -> ProxyHandle:
    """Start the proxy in its own session with no inherited stdio."""
    return subprocess.Popen(  # noqa: S603 - argv list, no shell, binary resolved by which()
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=dict(env),
        start_new_session=True,
    )


def _is_socket(path: Path) -> bool:
    try:
        return stat.S_ISSOCK(os.lstat(path).st_mode)
    except OSError:
        return False


def _stop(handle: ProxyHandle, proxy_dir: Path) -> None:
    if handle.poll() is None:
        handle.terminate()
        try:
            _ = handle.wait(_STOP_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            handle.kill()
    shutil.rmtree(proxy_dir, ignore_errors=True)


def _await_socket(
    handle: ProxyHandle, socket_path: Path, sleep: Callable[[float], None]
) -> EvalResult[None]:
    deadline = time.monotonic() + _READY_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if handle.poll() is not None:
            return _tamper("dbus_proxy_start_failed")
        if _is_socket(socket_path):
            return Ok(None)
        sleep(_READY_POLL_SECONDS)
    return _tamper("dbus_proxy_timeout")


def _make_proxy_dir(tmp_root: Path) -> EvalResult[Path]:
    proxy_dir = tmp_root / f"art-dbus-{secrets.token_hex(4)}"
    if len(os.fsencode(proxy_dir / "bus")) > MAX_UNIX_SOCKET_BYTES:
        return _tamper("dbus_socket_path_too_long")
    try:
        os.mkdir(proxy_dir, 0o700)
    except OSError:
        return _tamper("dbus_proxy_dir_failed")
    return Ok(proxy_dir)


def _launch(
    argv: tuple[str, ...], env: Mapping[str, str], spawn: ProxySpawner
) -> EvalResult[ProxyHandle]:
    try:
        return Ok(spawn(argv, env))
    except (OSError, subprocess.SubprocessError):
        return _tamper("dbus_proxy_start_failed")


@contextmanager
def dbus_proxy_lease(
    *,
    env: Mapping[str, str],
    which: Which,
    spawn: ProxySpawner = spawn_proxy,
    tmp_root: Path = Path("/tmp"),  # noqa: S108 - short AF_UNIX path required (ADR-0009)
    sleep: Callable[[float], None] = time.sleep,
) -> Generator[EvalResult[KeyringProjectionLease]]:
    """Yield a lease whose env points at a per-trial filtering proxy; stop it on exit."""
    upstream = env.get("DBUS_SESSION_BUS_ADDRESS", "")
    if not upstream:
        yield Error(
            CredentialUnavailableError(
                reason_code="missing_dbus_session_address",
                message=static_redacted_literal("No D-Bus session bus is available"),
            )
        )
        return
    binary = which("xdg-dbus-proxy")
    proxy_dir = binary.bind(lambda _: _make_proxy_dir(tmp_root))
    if isinstance(binary, Error) or isinstance(proxy_dir, Error):
        yield _tamper("missing_xdg_dbus_proxy")
        return
    socket_path = proxy_dir.ok / "bus"
    launched = _launch(build_dbus_proxy_argv(str(binary.ok), upstream, socket_path), env, spawn)
    if isinstance(launched, Error):
        shutil.rmtree(proxy_dir.ok, ignore_errors=True)
        yield Error(launched.error)
        return
    handle = launched.ok
    try:
        yield _await_socket(handle, socket_path, sleep).map(
            lambda _: KeyringProjectionLease(
                projected_env=HashTrieMap({"DBUS_SESSION_BUS_ADDRESS": f"unix:path={socket_path}"}),
                dbus_proxy_pid=Some(handle.pid),
            )
        )
    finally:
        _stop(handle, proxy_dir.ok)
