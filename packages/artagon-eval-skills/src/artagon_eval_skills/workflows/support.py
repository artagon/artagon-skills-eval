"""Shared validation and confined artifact access for skill evaluation."""

from __future__ import annotations

from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path

from expression import Error, Ok
from pydantic import ValidationError

from artagon_eval_core.domain.auth import ApiKeyAuth
from artagon_eval_core.domain.billing import enforce_subscription_no_metered_env
from artagon_eval_core.domain.errors import BillingGuardError, EvalResult, SchemaUsageError
from artagon_eval_core.domain.primitives import (
    ConfinedScratchPath,
    RedactedStr,
    static_redacted_literal,
)
from artagon_eval_core.domain.protocol import ArmSpec, DraftProtocol, ResolvedProtocol
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_core.ports.effects import FilesystemPort
from artagon_eval_core.shell.custody_fs import tamper


def invalid[T](reason: str, message: RedactedStr) -> EvalResult[T]:
    return Error(SchemaUsageError(reason_code=reason, message=message))


def billing_refusal[T]() -> EvalResult[T]:
    return Error(
        BillingGuardError(
            reason_code="skill_eval_subscription_required",
            message=static_redacted_literal("Skill evaluation requires subscription-only auth"),
        )
    )


def guard_arms(env: Mapping[str, str], arms: tuple[ArmSpec, ...]) -> EvalResult[None]:
    checked = enforce_subscription_no_metered_env(env)
    if isinstance(checked, Error):
        return checked
    if any(isinstance(arm.auth, ApiKeyAuth) or not arm.is_subscription_clean() for arm in arms):
        return billing_refusal()
    return Ok(None)


def guard_protocol(
    env: Mapping[str, str], protocol: DraftProtocol | ResolvedProtocol
) -> EvalResult[None]:
    arms = (
        protocol.arms
        if isinstance(protocol, DraftProtocol)
        else tuple(arm.spec for arm in protocol.arms)
    )
    checked = guard_arms(env, arms)
    if isinstance(checked, Error):
        return checked
    if any(isinstance(member.auth, ApiKeyAuth) for member in protocol.judge.members()):
        return billing_refusal()
    return Ok(None)


def confine_run(
    fs: FilesystemPort, repo_root: Path, run_dir: Path, *, create: bool = False
) -> EvalResult[ConfinedScratchPath]:
    if ".." in run_dir.parts:
        return Error(tamper("run_dir_outside_scratch"))
    try:
        root = repo_root.resolve(strict=True)
        relative = _run_relative(repo_root, root, run_dir)
    except (ValueError, OSError):
        return Error(tamper("run_dir_outside_scratch"))
    if len(relative.parts) != 3 or relative.parts[:2] != ("scratch", "skill-eval"):
        return Error(tamper("run_dir_outside_scratch"))
    return fs.resolve_contained(root, relative.as_posix()).bind(
        lambda path: fs.confine_scratch_dir(root, path, create=create)
    )


def _run_relative(repo_root: Path, resolved: Path, run_dir: Path) -> Path:
    if not run_dir.is_absolute():
        return run_dir
    if run_dir.is_relative_to(resolved):
        return run_dir.relative_to(resolved)
    return run_dir.relative_to(repo_root.absolute())


def read_model[T: FrozenModel](fs: FilesystemPort, path: Path, model: type[T]) -> EvalResult[T]:
    return fs.read_regular_bytes(path).bind(lambda raw: decode_model(model, raw))


def decode_model[T: FrozenModel](model: type[T], raw: str | bytes) -> EvalResult[T]:
    try:
        return Ok(model.model_validate_json(raw, strict=True))
    except ValidationError:
        return invalid(
            "invalid_workflow_document", static_redacted_literal("Invalid workflow JSON")
        )


def write_model(fs: FilesystemPort, path: Path, model: FrozenModel) -> EvalResult[None]:
    return fs.atomic_write_0600(path, (model.model_dump_json() + "\n").encode())


def content_digest(content: str) -> str:
    return sha256(content.encode()).hexdigest()
