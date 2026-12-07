"""Fail-closed subscription credential preflight for `claude`, `codex`, `agy`, and `copilot`.

macOS keeps subscription OAuth state in the login Keychain, which an isolated trial `HOME`
cannot read. A trial therefore needs a dedicated credential file or eval token; when none
exists the preflight returns `Error(CredentialUnavailableError)` (exit 3) before any spawn.
Only credential locations and variable names are recorded, never a credential value.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

from expression import NOTHING, Error, Ok, Option, Some

from artagon_eval_core.domain.errors import CredentialUnavailableError, EvalError, EvalResult
from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.primitives import CatalogHarnessName, static_redacted_literal
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_core.shell.custody_fs import is_symlink, tamper

__all__ = [
    "AuthProbe",
    "SubscriptionSource",
    "SubscriptionSourceKind",
    "preflight_subscription_auth",
]

SubscriptionSourceKind = Literal["credential_file", "eval_token", "env_token", "keyring_session"]

_CLAUDE_CREDENTIALS: Final[str] = ".credentials.json"
_CLAUDE_TOKEN: Final[str] = "CLAUDE_EVAL_OAUTH_TOKEN"  # noqa: S105 - variable name, not a secret
_COPILOT_TOKEN: Final[str] = "COPILOT_EVAL_GITHUB_TOKEN"  # noqa: S105 - variable name
_COPILOT_ENV_TOKEN: Final[str] = "COPILOT_GITHUB_TOKEN"  # noqa: S105 - variable name


class SubscriptionSource(FrozenModel):
    """Where one harness subscription credential comes from; holds names and paths only."""

    harness: CatalogHarnessName
    kind: SubscriptionSourceKind
    credential_path: NullableOption[Path] = NOTHING
    token_name: NullableOption[str] = NOTHING
    child_env_var: NullableOption[str] = NOTHING


@dataclass(frozen=True, slots=True)
class AuthProbe:
    """Injected host facts: environment, platform name, operator home, and token lookup."""

    env: Mapping[str, str]
    system_name: str
    operator_home: Path
    read_eval_token: Callable[[str], EvalResult[str]]

    @property
    def is_macos(self) -> bool:
        return self.system_name == "Darwin"

    def env_dir(self, name: str) -> tuple[Path, ...]:
        value = self.env.get(name, "")
        return (Path(value),) if value else ()

    def has_token(self, token_name: str) -> bool:
        """True when the eval token is readable; the value is discarded at once."""
        return self.read_eval_token(token_name).map(bool).default_value(False)


def _missing(reason_code: str) -> EvalError:
    return CredentialUnavailableError(
        reason_code=reason_code,
        message=static_redacted_literal(
            "No isolated subscription credential is available for this harness"
        ),
    )


def _first_file(candidates: tuple[Path, ...]) -> EvalResult[Option[Path]]:
    """First existing credential file; a symlinked credential fails closed (exit 5)."""
    for candidate in candidates:
        if is_symlink(candidate):
            return Error(tamper("credential_symlink"))
        if candidate.is_file():
            return Ok(Some(candidate))
    return Ok(NOTHING)


def _file_source(harness: CatalogHarnessName, path: Path) -> SubscriptionSource:
    return SubscriptionSource(harness=harness, kind="credential_file", credential_path=Some(path))


def _token_source(
    harness: CatalogHarnessName, token_name: str, child_env_var: str
) -> SubscriptionSource:
    return SubscriptionSource(
        harness=harness,
        kind="eval_token",
        token_name=Some(token_name),
        child_env_var=Some(child_env_var),
    )


def _claude(probe: AuthProbe) -> EvalResult[SubscriptionSource]:
    dirs = (
        *probe.env_dir("CLAUDE_EVAL_CONFIG_DIR"),
        probe.operator_home / ".config" / "agents" / "claude-eval-auth",
        probe.operator_home / ".claude",
    )

    def choose(found: Option[Path]) -> EvalResult[SubscriptionSource]:
        match found:
            case Some(path):
                return Ok(_file_source("claude", path))
            case _ if probe.has_token(_CLAUDE_TOKEN):
                return Ok(_token_source("claude", _CLAUDE_TOKEN, "CLAUDE_CODE_OAUTH_TOKEN"))
            case _:
                return Error(_missing("claude_subscription_missing"))

    return _first_file(tuple(base / _CLAUDE_CREDENTIALS for base in dirs)).bind(choose)


def _codex(probe: AuthProbe) -> EvalResult[SubscriptionSource]:
    dirs = (
        *probe.env_dir("CODEX_EVAL_HOME"),
        *probe.env_dir("CODEX_HOME"),
        probe.operator_home / ".codex",
    )

    def choose(found: Option[Path]) -> EvalResult[SubscriptionSource]:
        return found.map(lambda path: _file_source("codex", path)).to_result(
            _missing("codex_subscription_missing")
        )

    return _first_file(tuple(base / "auth.json" for base in dirs)).bind(choose)


def _agy(probe: AuthProbe) -> EvalResult[SubscriptionSource]:
    """macOS always fails closed: the Keychain-bound login cannot enter an isolated trial."""
    if probe.is_macos or not probe.env.get("DBUS_SESSION_BUS_ADDRESS"):
        return Error(_missing("agy_subscription_missing"))
    return Ok(SubscriptionSource(harness="agy", kind="keyring_session"))


def _copilot_files(probe: AuthProbe) -> tuple[Path, ...]:
    """`config.json` only points at the Keychain on macOS, so it does not count there."""
    home = probe.operator_home / ".copilot"
    dirs = (*probe.env_dir("COPILOT_EVAL_HOME"), home)
    names = ("hosts.json",) if probe.is_macos else ("hosts.json", "config.json")
    return tuple(base / name for base in dirs for name in names)


def _copilot(probe: AuthProbe) -> EvalResult[SubscriptionSource]:
    if probe.env.get(_COPILOT_ENV_TOKEN):
        return Ok(
            SubscriptionSource(
                harness="copilot",
                kind="env_token",
                token_name=Some(_COPILOT_ENV_TOKEN),
                child_env_var=Some(_COPILOT_ENV_TOKEN),
            )
        )
    if probe.has_token(_COPILOT_TOKEN):
        return Ok(_token_source("copilot", _COPILOT_TOKEN, _COPILOT_ENV_TOKEN))

    def choose(found: Option[Path]) -> EvalResult[SubscriptionSource]:
        return found.map(lambda path: _file_source("copilot", path)).to_result(
            _missing("copilot_subscription_missing")
        )

    return _first_file(_copilot_files(probe)).bind(choose)


def preflight_subscription_auth(
    harness: CatalogHarnessName, probe: AuthProbe
) -> EvalResult[SubscriptionSource]:
    """Locate an isolated subscription credential or fail closed with exit 3."""
    match harness:
        case "claude":
            return _claude(probe)
        case "codex":
            return _codex(probe)
        case "agy":
            return _agy(probe)
        case "copilot":
            return _copilot(probe)
        case _:
            return Error(_missing("subscription_auth_unsupported"))
