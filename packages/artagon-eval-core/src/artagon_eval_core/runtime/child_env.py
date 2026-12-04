"""Build explicit child environments without inheriting host credentials."""

from __future__ import annotations

from pathlib import Path
from typing import Final

from expression import Error, Ok, Some
from pydantic import Field
from rpds import HashTrieMap

from artagon_eval_core.domain.auth import ApiKeyAuth
from artagon_eval_core.domain.billing import (
    METERED_BILLING_ENV_VARS,
    enforce_subscription_no_metered_env,
)
from artagon_eval_core.domain.errors import (
    BillingGuardError,
    EvalResult,
    IsolationTamperError,
    SchemaUsageError,
)
from artagon_eval_core.domain.primitives import static_redacted_literal
from artagon_eval_core.domain.types import FrozenModel, PersistentMap
from artagon_eval_core.ports.filesystem import FilesystemPort
from artagon_eval_core.ports.keyring import KeyringPort

_PASSTHROUGH: Final = frozenset(
    (
        "PATH",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TERM",
        "TZ",
        "SSL_CERT_FILE",
        "REQUESTS_CA_BUNDLE",
        "SYSTEMROOT",
        "NO_COLOR",
        "CI",
        "GIT_TERMINAL_PROMPT",
        "GIT_CONFIG_NOSYSTEM",
        "GIT_CONFIG_GLOBAL",
        "ARTHARNESS_TRIAL_ID",
        "ARTHARNESS_TRIAL_ROOT",
        "ARTHARNESS_WORKSPACE_DIR",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC",
        "COPILOT_DISABLE_LOGIN_SHELL_ENV",
        "WAZA_WORKSPACE_DIR",
        "WAZA_OUTPUT_PATH",
    )
)


_TRIAL_PATHS: Final = frozenset(
    (
        "TMPDIR",
        "HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_STATE_HOME",
        "XDG_CACHE_HOME",
        "CLAUDE_CONFIG_DIR",
        "CODEX_HOME",
        "COPILOT_HOME",
        "KIMI_CODE_HOME",
    )
)


def _empty_env() -> HashTrieMap[str, str]:
    return HashTrieMap()


class ChildEnvSpec(FrozenModel):
    ambient: PersistentMap[str, str] = Field(default_factory=_empty_env, repr=False, exclude=True)
    projected: PersistentMap[str, str] = Field(default_factory=_empty_env, repr=False, exclude=True)


def _allowed(spec: ChildEnvSpec) -> EvalResult[PersistentMap[str, str]]:
    pairs = (
        (name, value)
        for env in (spec.ambient, spec.projected)
        for name, value in env.items()
        if name in _PASSTHROUGH and value
    )
    values = dict(pairs)
    if any("\0" in value for value in values.values()):
        return Error(
            SchemaUsageError(
                reason_code="invalid_child_env",
                message=static_redacted_literal("Invalid child environment value"),
            )
        )
    return Ok(HashTrieMap(values))


class ChildEnvBuilder:
    def __init__(self, *, fs: FilesystemPort | None = None, trial_root: Path | None = None) -> None:
        self._fs = fs
        self._trial_root = trial_root

    def _project(
        self, spec: ChildEnvSpec, env: PersistentMap[str, str]
    ) -> EvalResult[PersistentMap[str, str]]:
        for name, value in spec.projected.items():
            if name in _TRIAL_PATHS and value:
                path = self._project_path(value)
                if isinstance(path, Error):
                    return Error(path.error)
                env = env.insert(name, str(path.ok))
        return Ok(env)

    def _project_path(self, value: str) -> EvalResult[Path]:
        root, fs = self._trial_root, self._fs
        path = Path(value)
        if root is None or fs is None or not root.is_absolute() or root not in path.parents:
            return Error(
                IsolationTamperError(
                    reason_code="unconfined_child_path",
                    message=static_redacted_literal(
                        "Projected child path must be inside the trial root"
                    ),
                )
            )
        return fs.resolve_contained(root, path.relative_to(root).as_posix())

    def _base(self, spec: ChildEnvSpec) -> EvalResult[PersistentMap[str, str]]:
        return _allowed(spec).bind(lambda env: self._project(spec, env))

    def build_subscription_env(self, spec: ChildEnvSpec) -> EvalResult[PersistentMap[str, str]]:
        # Check layers independently so an empty projection cannot conceal ambient billing.
        return (
            enforce_subscription_no_metered_env(spec.ambient)
            .bind(lambda _: enforce_subscription_no_metered_env(spec.projected))
            .bind(lambda _: self._base(spec))
        )

    def build_api_key_env(
        self, spec: ChildEnvSpec, auth: ApiKeyAuth, keyring: KeyringPort
    ) -> EvalResult[PersistentMap[str, str]]:
        name = auth.api_key_env_var
        if (
            not isinstance(name, Some)
            or name.value not in METERED_BILLING_ENV_VARS
            or not name.value.endswith(("API_KEY", "TOKEN"))
        ):
            return Error(
                BillingGuardError(
                    reason_code="invalid_api_key_env_name",
                    message=static_redacted_literal("Expected an explicit provider key variable"),
                )
            )

        def inject(env: PersistentMap[str, str], key: str) -> EvalResult[PersistentMap[str, str]]:
            if not key or "\0" in key:
                return Error(
                    BillingGuardError(
                        reason_code="invalid_api_key",
                        message=static_redacted_literal("Invalid projected provider key"),
                    )
                )
            return Ok(env.insert(name.value, key))

        return self._base(spec).bind(
            lambda env: keyring.resolve_api_key(auth.api_key_ref).bind(lambda key: inject(env, key))
        )
