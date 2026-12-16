"""Confined ADR-0012 trampoline shim and descriptor staging inside the trial root."""

from __future__ import annotations

import os
import secrets
import shlex
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Final

from expression import Error, Ok

from artagon_eval_core.domain.auth import ApiKeyAuth, SubscriptionAuth
from artagon_eval_core.domain.errors import BillingGuardError, EvalResult, SchemaUsageError
from artagon_eval_core.domain.planner_models import TrialPlan
from artagon_eval_core.domain.primitives import ExecutionMode, static_redacted_literal
from artagon_eval_core.ports.effects import FilesystemPort, SecretScrubberPort
from artagon_eval_core.shell.custody_dirfd import cleanup_secret_files
from artagon_eval_core.shell.custody_fs import atomic_write_mode, is_symlink, tamper
from artagon_eval_core.shell.materializer_config import write_confined
from artagon_eval_core.shell.workspace import TrialLayout
from artagon_eval_core.shims import TRAMPOLINE_MODULE, HotPathShimDescriptor, encode_json_bytes

__all__ = [
    "ShimContext",
    "StagedShim",
    "cleanup_secret_files",
    "render_shim_wrapper",
    "shim_target_binary",
    "stage_shim",
]

type _Auth = SubscriptionAuth | ApiKeyAuth

_DESCRIPTOR_HARNESSES: Final[frozenset[str]] = frozenset(("claude", "codex", "agy", "copilot"))
_DESCRIPTOR_PIN_MODES: Final[frozenset[str]] = frozenset(("nix", "host"))
_NO_SECRETS: Final[Mapping[str, str]] = MappingProxyType({})
_DESCRIPTOR_SCHEMA_VERSION: Final[str] = "harness-eval-descriptor/v1"


@dataclass(frozen=True, slots=True)
class ShimContext:
    """Supervisor-owned descriptor metadata passed when staging the trampoline shim."""

    campaign_id: str = "standalone"
    arm_id: str = "standalone"
    task_id: str = "standalone"
    execution_mode: ExecutionMode = "headless"
    model: str | None = None
    effort: str | None = None
    otlp_endpoint: str | None = None
    otlp_bearer_token: str | None = field(default=None, repr=False)
    scrubber: SecretScrubberPort | None = None
    python_executable: str | None = None


@dataclass(frozen=True, slots=True)
class StagedShim:
    """Confined shim files staged for one trial; secret values stay hidden from repr()."""

    staged_paths: tuple[str, ...] = ()
    child_secret_env: Mapping[str, str] = field(default=_NO_SECRETS, repr=False)
    registered_secrets: tuple[str, ...] = field(default=(), repr=False)
    hook_hmac_key_hex: str | None = field(default=None, repr=False)
    secret_files: tuple[Path, ...] = ()
    shim_staged: bool = False


def _real(path: Path) -> Path:
    return Path(os.path.realpath(path))


def _schema_error(reason: str) -> SchemaUsageError:
    msg = static_redacted_literal("Trampoline shim descriptor could not be constructed")
    return SchemaUsageError(reason_code=reason, message=msg)


def _write_confined_executable_0700(
    fs: FilesystemPort, root: Path, path: Path, text: str
) -> EvalResult[str]:
    """Atomically write an owner-only 0700 executable strictly inside `root`."""
    real_root, parent = _real(root), _real(path.parent)
    inside = parent == real_root or real_root in parent.parents
    if not inside or is_symlink(path) or is_symlink(path.parent):
        return Error(tamper("staging_outside_trial_root"))
    target = parent / path.name
    return (
        fs.create_private_dir_0700(parent)
        .bind(lambda _: atomic_write_mode(target, text.encode("utf-8"), mode=0o700))
        .map(lambda _: str(target))
    )


def render_shim_wrapper(python_executable: str, descriptor_path: Path) -> str:
    """Render a POSIX `/bin/sh` wrapper preserving `sys.executable` venv resolution."""
    exe, desc = shlex.quote(python_executable), shlex.quote(str(descriptor_path))
    return f'#!/bin/sh\nexec {exe} -P -s -m {TRAMPOLINE_MODULE} --descriptor {desc} -- "$@"\n'


def shim_target_binary(plan: TrialPlan, layout: TrialLayout) -> EvalResult[Path | None]:
    """Return the confined wrapper path when `plan.argv[0]` targets `layout.shim_bin`."""
    if not plan.argv or not Path(plan.argv[0]).is_absolute():
        return Ok(None)
    exe = Path(plan.argv[0])
    real_root, real_shim = _real(layout.root), _real(layout.shim_bin)
    if real_root not in real_shim.parents or is_symlink(layout.shim_bin):
        return Error(tamper("staging_outside_trial_root"))
    if _real(exe.parent) != real_shim:
        return Ok(None)
    if exe.name in ("", ".", "..") or is_symlink(exe):
        return Error(tamper("staging_outside_trial_root"))
    return Ok(real_shim / exe.name)


@dataclass(frozen=True, slots=True)
class _AuthPlan:
    api_key_env_name: str | None = None
    secret_api_key_path: Path | None = None
    secret_value: str | None = field(default=None, repr=False)
    child_secret_env: Mapping[str, str] = field(default=_NO_SECRETS, repr=False)
    registered_secrets: tuple[str, ...] = field(default=(), repr=False)


def _plan_auth_staging(
    plan: TrialPlan, auth: _Auth, real_root: Path, secret_env: Mapping[str, str], hmac_key: str
) -> EvalResult[_AuthPlan]:
    """Validate API-key material before writing any secret file to disk."""
    if not isinstance(auth, ApiKeyAuth):
        env_map = MappingProxyType(dict(secret_env))
        return Ok(_AuthPlan(child_secret_env=env_map, registered_secrets=(hmac_key,)))
    fallback = plan.secret_env_keys[0] if plan.secret_env_keys else auth.api_key_ref
    env_name = auth.api_key_env_var.default_value(fallback)
    secret_value = secret_env.get(env_name, "").rstrip("\r\n")
    if not secret_value:
        msg = static_redacted_literal("API-key credential could not be staged for trampoline")
        return Error(BillingGuardError(reason_code="missing_api_key_secret", message=msg))
    remaining = MappingProxyType({k: v for k, v in secret_env.items() if k != env_name})
    key_path = real_root / "secret" / "api_key"
    return Ok(_AuthPlan(env_name, key_path, secret_value, remaining, (hmac_key, secret_value)))


def _build_descriptor_payload(
    plan: TrialPlan,
    auth: _Auth,
    real_root: Path,
    real_trace: Path,
    ctx: ShimContext,
    hmac_key: str,
    auth_plan: _AuthPlan,
) -> EvalResult[bytes]:
    if plan.harness not in _DESCRIPTOR_HARNESSES:
        return Error(_schema_error("unsupported_shim_harness"))
    if plan.binary.effective_pin_mode not in _DESCRIPTOR_PIN_MODES:
        return Error(_schema_error("invalid_shim_pin_mode"))
    key_path = str(auth_plan.secret_api_key_path) if auth_plan.secret_api_key_path else None
    payload: dict[str, object] = {
        "schema_version": _DESCRIPTOR_SCHEMA_VERSION,
        "trial_id": str(plan.trial_id),
        "campaign_id": ctx.campaign_id,
        "arm_id": ctx.arm_id,
        "task_id": ctx.task_id,
        "harness": plan.harness,
        "model": ctx.model or None,
        "effort": ctx.effort or None,
        "auth_mode": auth.auth_mode,
        "pin_mode": plan.binary.effective_pin_mode,
        "execution_mode": ctx.execution_mode,
        "trial_root": str(real_root),
        "workspace_dir": plan.cwd,
        "real_binary": plan.binary.real_binary,
        "expected_binary_sha256": plan.binary.sha256,
        "expected_binary_size": plan.binary.size,
        "expected_binary_mtime_ns": plan.binary.mtime_ns,
        "shim_receipt_path": str(real_trace / "shim-exec.json"),
        "child_execs_path": str(real_trace / "child-execs.jsonl"),
        "secret_api_key_path": key_path,
        "secret_env_path": None,
        "api_key_env_name": auth_plan.api_key_env_name,
        "extra_argv": [],
        "injected_env": {},
        "scrubbed_env_keys": list(plan.scrubbed_env_keys),
        "hook_socket_path": str(real_trace / "hook.sock"),
        "hook_fallback_path": str(real_trace / "hook-fallback.jsonl"),
        "hook_hmac_key_hex": hmac_key,
        "otlp_endpoint": ctx.otlp_endpoint or None,
        "otlp_bearer_token": ctx.otlp_bearer_token or None,
        "copilot_otel_file_path": plan.env.get("COPILOT_OTEL_FILE_EXPORTER_PATH") or None,
        "hook_stdout_acks": {},
    }
    try:
        _ = HotPathShimDescriptor.from_mapping(payload)
    except (TypeError, ValueError):
        return Error(_schema_error("invalid_shim_descriptor"))
    return Ok(encode_json_bytes(payload))


def _write_shim_files(
    fs: FilesystemPort,
    real_root: Path,
    wrapper_path: Path,
    python_exe: str,
    desc_text: str,
    hmac_key: str,
    auth_plan: _AuthPlan,
) -> EvalResult[StagedShim]:
    desc = write_confined(fs, real_root, real_root / "descriptor.json", desc_text)
    if isinstance(desc, Error):
        return Error(desc.error)
    wrap_text = render_shim_wrapper(python_exe, Path(desc.ok))
    wrap = _write_confined_executable_0700(fs, real_root, wrapper_path, wrap_text)
    if isinstance(wrap, Error):
        return Error(wrap.error)
    sec_paths: tuple[str, ...] = ()
    sec_files: tuple[Path, ...] = ()
    if auth_plan.secret_api_key_path is not None and auth_plan.secret_value is not None:
        sec = write_confined(
            fs, real_root, auth_plan.secret_api_key_path, auth_plan.secret_value + "\n"
        )
        if isinstance(sec, Error):
            return Error(sec.error)
        sec_paths, sec_files = (sec.ok,), (Path(sec.ok),)
    return Ok(
        StagedShim(
            (desc.ok, wrap.ok, *sec_paths),
            auth_plan.child_secret_env,
            auth_plan.registered_secrets,
            hmac_key,
            sec_files,
            True,
        )
    )


def _stage_for_target(
    fs: FilesystemPort,
    plan: TrialPlan,
    auth: _Auth,
    layout: TrialLayout,
    wrapper_path: Path,
    secret_env: Mapping[str, str],
    ctx: ShimContext,
) -> EvalResult[StagedShim]:
    python_exe = sys.executable if ctx.python_executable is None else ctx.python_executable
    if not python_exe or not Path(python_exe).is_absolute():
        return Error(_schema_error("invalid_python_executable"))
    real_root, real_trace = _real(layout.root), _real(layout.trace)
    hmac_key = secrets.token_hex(32)
    auth_plan = _plan_auth_staging(plan, auth, real_root, secret_env, hmac_key)
    if isinstance(auth_plan, Error):
        return Error(auth_plan.error)
    if ctx.scrubber is not None:
        ctx.scrubber.register_exact_secrets(auth_plan.ok.registered_secrets)
    enc = _build_descriptor_payload(plan, auth, real_root, real_trace, ctx, hmac_key, auth_plan.ok)
    if isinstance(enc, Error):
        return Error(enc.error)
    return _write_shim_files(
        fs, real_root, wrapper_path, python_exe, enc.ok.decode("utf-8"), hmac_key, auth_plan.ok
    )


def stage_shim(
    fs: FilesystemPort,
    plan: TrialPlan,
    auth: _Auth,
    layout: TrialLayout,
    secret_env: Mapping[str, str],
    context: ShimContext | None = None,
) -> EvalResult[StagedShim]:
    """Stage `descriptor.json` (0600) and `shim-bin/<binary>` (0700) when `plan.argv` targets it."""
    target = shim_target_binary(plan, layout)
    if isinstance(target, Error):
        return Error(target.error)
    if target.ok is None:
        return Ok(StagedShim(child_secret_env=MappingProxyType(dict(secret_env))))
    return _stage_for_target(
        fs, plan, auth, layout, target.ok, secret_env, context or ShimContext()
    )
