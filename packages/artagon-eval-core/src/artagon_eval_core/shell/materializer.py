"""Materialize one isolated trial: billing canary, auth preflight, private HOME, and staging.

Order is fail-closed: the subscription billing canary (exit 4) and the HOME isolation canary
(exit 5) run first, then the credential preflight (exit 3), and only then are files written.
The operator-skill leak canary runs last, over everything that was staged.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Final

from expression import Error, Ok

from artagon_eval_core.domain.auth import ApiKeyAuth, SubscriptionAuth
from artagon_eval_core.domain.billing import detect_metered_billing_env
from artagon_eval_core.domain.capability import HookTargetRouting
from artagon_eval_core.domain.errors import BillingGuardError, EvalResult
from artagon_eval_core.domain.planner_models import TrialPlan
from artagon_eval_core.domain.primitives import static_redacted_literal
from artagon_eval_core.plugins.hookspecs import HookContribution
from artagon_eval_core.ports.effects import FilesystemPort
from artagon_eval_core.shell.custody_fs import tamper
from artagon_eval_core.shell.materializer_auth import (
    AuthProbe,
    SubscriptionSource,
    preflight_subscription_auth,
)
from artagon_eval_core.shell.materializer_config import (
    CassetteCommand,
    no_cassette_command,
    stage_hooks,
    stage_mcp_config,
    stage_system_prompt,
)
from artagon_eval_core.shell.materializer_shim import (
    ShimContext,
    cleanup_secret_files,
    stage_shim,
)
from artagon_eval_core.shell.workspace import TrialLayout

__all__ = [
    "ISOLATED_HOME_SUBDIRS",
    "MaterializedTrial",
    "MaterializerDeps",
    "TrialStaging",
    "billing_canary",
    "home_isolation_canary",
    "materialize_trial",
    "operator_skill_canary",
    "prepare_isolated_home",
]

ISOLATED_HOME_SUBDIRS: Final[tuple[str, ...]] = (
    ".config",
    ".cache",
    ".local/share",
    ".local/state",
)
_HOME_ENV_KEYS: Final[tuple[str, ...]] = (
    "HOME",
    "XDG_CONFIG_HOME",
    "XDG_CACHE_HOME",
    "XDG_DATA_HOME",
    "XDG_STATE_HOME",
    "CLAUDE_CONFIG_DIR",
    "CODEX_HOME",
    "COPILOT_HOME",
    "GEMINI_CONFIG_DIR",
)
_MAX_CANARY_DEPTH: Final[int] = 6
_MAX_CREDENTIAL_BYTES: Final[int] = 1_048_576
_NO_SECRETS: Final[Mapping[str, str]] = MappingProxyType({})

type _Auth = SubscriptionAuth | ApiKeyAuth
type _Projection = tuple[Mapping[str, str], SubscriptionSource | None, tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class MaterializerDeps:
    """Injected effects: filesystem, host auth probe, and the API-key resolver."""

    fs: FilesystemPort
    probe: AuthProbe
    resolve_api_key: Callable[[str], EvalResult[str]]


@dataclass(frozen=True, slots=True)
class TrialStaging:
    """Optional files to stage: system prompt text, cassette proxy argv, hooks, and shim."""

    system_prompt_text: str | None = None
    cassette_command: CassetteCommand = no_cassette_command
    hook_routing: HookTargetRouting | None = None
    hook_contributions: tuple[HookContribution, ...] = ()
    shim: ShimContext | None = None


@dataclass(frozen=True, slots=True)
class MaterializedTrial:
    """Spawn-ready trial; `secret_env` values never appear in `repr` or in a model dump."""

    env: Mapping[str, str]
    secret_env: Mapping[str, str] = field(repr=False)
    credential: SubscriptionSource | None
    staged_paths: tuple[str, ...]
    registered_secrets: tuple[str, ...] = field(default=(), repr=False)
    hook_hmac_key_hex: str | None = field(default=None, repr=False)
    secret_files: tuple[Path, ...] = ()
    shim_staged: bool = False


def billing_canary(plan: TrialPlan, auth: _Auth) -> EvalResult[None]:
    """Subscription trials must carry no metered variable in the child or MCP server env."""
    if isinstance(auth, ApiKeyAuth):
        return Ok(None)
    merged = {**dict(plan.env.items())}
    for server in plan.mcp_servers:
        merged.update(server.env.items())
    offending = detect_metered_billing_env(merged)
    if not offending:
        return Ok(None)
    return Error(
        BillingGuardError(
            reason_code="canary_subscription_metered_env",
            message=static_redacted_literal(
                "Subscription trial environment carries metered billing variables"
            ),
            offending_vars=offending,
        )
    )


def _inside(root: Path, raw: str) -> bool:
    real = Path(os.path.realpath(raw))
    return real == root or root in real.parents


def home_isolation_canary(plan: TrialPlan, layout: TrialLayout) -> EvalResult[None]:
    """`HOME` must be set, and every home-like variable must point inside the trial root."""
    root = Path(os.path.realpath(layout.root))
    present = tuple(plan.env[key] for key in _HOME_ENV_KEYS if plan.env.get(key))
    if not plan.env.get("HOME") or not all(_inside(root, value) for value in present):
        return Error(tamper("home_not_isolated"))
    return Ok(None)


def prepare_isolated_home(fs: FilesystemPort, layout: TrialLayout) -> EvalResult[None]:
    """Create the private XDG directory skeleton under the trial `HOME`."""
    for rel in ISOLATED_HOME_SUBDIRS:
        made = fs.create_private_dir_0700(layout.home / rel)
        if isinstance(made, Error):
            return Error(made.error)
    return Ok(None)


def _escapes(root: Path, path: Path) -> bool:
    return os.path.islink(path) and not _inside(root, str(path))


def operator_skill_canary(layout: TrialLayout) -> EvalResult[None]:
    """No link under the trial home may resolve outside the trial root (operator skills)."""
    root = Path(os.path.realpath(layout.root))
    for base in (layout.home, layout.harness_home):
        for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
            current = Path(dirpath)
            if any(_escapes(root, current / name) for name in (*dirnames, *filenames)):
                return Error(tamper("operator_skill_leaked"))
            if len(current.relative_to(base).parts) >= _MAX_CANARY_DEPTH:
                dirnames.clear()
    return Ok(None)


def _copy_credential(
    deps: MaterializerDeps, layout: TrialLayout, source: SubscriptionSource, path: Path
) -> EvalResult[_Projection]:
    target = layout.harness_home / path.name
    return (
        deps.fs.read_regular_bytes(path, max_bytes=_MAX_CREDENTIAL_BYTES)
        .bind(lambda data: deps.fs.atomic_write_0600(target, data))
        .map(lambda _: (_NO_SECRETS, source, (str(target),)))
    )


def _token_projection(
    deps: MaterializerDeps, source: SubscriptionSource, token_name: str
) -> EvalResult[_Projection]:
    child_var = source.child_env_var.default_value(token_name)
    ambient = deps.probe.env.get(token_name, "") if source.kind == "env_token" else ""
    value: EvalResult[str] = Ok(ambient) if ambient else deps.probe.read_eval_token(token_name)
    return value.map(lambda secret: ({child_var: secret}, source, ()))


def _project_subscription(
    deps: MaterializerDeps, layout: TrialLayout, source: SubscriptionSource
) -> EvalResult[_Projection]:
    if source.credential_path.is_some():
        return _copy_credential(deps, layout, source, source.credential_path.value)
    if source.token_name.is_some():
        return _token_projection(deps, source, source.token_name.value)
    return Ok((_NO_SECRETS, source, ()))


def _project_auth(
    deps: MaterializerDeps, plan: TrialPlan, auth: _Auth, layout: TrialLayout
) -> EvalResult[_Projection]:
    match auth:
        case SubscriptionAuth():
            return preflight_subscription_auth(plan.harness, deps.probe).bind(
                lambda source: _project_subscription(deps, layout, source)
            )
        case ApiKeyAuth():
            fallback = plan.secret_env_keys[0] if plan.secret_env_keys else auth.api_key_ref
            env_var = auth.api_key_env_var.default_value(fallback)
            return deps.resolve_api_key(auth.api_key_ref).map(
                lambda secret: ({env_var: secret}, None, ())
            )


def _stage_files(
    deps: MaterializerDeps, plan: TrialPlan, layout: TrialLayout, staging: TrialStaging
) -> EvalResult[tuple[str, ...]]:
    fs, root = deps.fs, layout.root
    mcp = stage_mcp_config(fs, plan, root, cassette_command=staging.cassette_command)
    prompt = stage_system_prompt(fs, plan, root, staging.system_prompt_text)
    hooks = stage_hooks(
        fs,
        staging.hook_routing,
        staging.hook_contributions,
        root=root,
        home=layout.home,
        harness_home=layout.harness_home,
    )
    staged: tuple[str, ...] = ()
    for part in (mcp, prompt, hooks):
        if isinstance(part, Error):
            return Error(part.error)
        staged = (*staged, *part.ok)
    return Ok(staged)


def materialize_trial(
    deps: MaterializerDeps,
    plan: TrialPlan,
    auth: _Auth,
    layout: TrialLayout,
    staging: TrialStaging | None = None,
) -> EvalResult[MaterializedTrial]:
    """Run every pre-spawn canary and stage the trial; no harness process is started here."""
    files = staging or TrialStaging()

    def assemble(projection: _Projection) -> EvalResult[MaterializedTrial]:
        secret_env, credential, copied = projection
        staged = _stage_files(deps, plan, layout, files)
        if isinstance(staged, Error):
            return Error(staged.error)
        shim = stage_shim(deps.fs, plan, auth, layout, secret_env, files.shim)
        if isinstance(shim, Error):
            return Error(shim.error)
        paths = (*copied, *staged.ok, *shim.ok.staged_paths)
        canary = operator_skill_canary(layout)
        if isinstance(canary, Error):
            scrubber = files.shim.scrubber if files.shim is not None else None
            cleaned = cleanup_secret_files(
                layout.root, shim.ok.secret_files, prior_error=canary.error, scrubber=scrubber
            )
            return Error(cleaned.error) if isinstance(cleaned, Error) else Error(canary.error)
        return Ok(
            MaterializedTrial(
                MappingProxyType(dict(plan.env.items())),
                shim.ok.child_secret_env,
                credential,
                paths,
                shim.ok.registered_secrets,
                shim.ok.hook_hmac_key_hex,
                shim.ok.secret_files,
                shim.ok.shim_staged,
            )
        )

    return (
        billing_canary(plan, auth)
        .bind(lambda _: home_isolation_canary(plan, layout))
        .bind(lambda _: _project_auth_after_home(deps, plan, auth, layout))
        .bind(assemble)
    )


def _project_auth_after_home(
    deps: MaterializerDeps, plan: TrialPlan, auth: _Auth, layout: TrialLayout
) -> EvalResult[_Projection]:
    return prepare_isolated_home(deps.fs, layout).bind(
        lambda _: _project_auth(deps, plan, auth, layout)
    )
