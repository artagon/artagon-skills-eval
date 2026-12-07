"""Manifest model policy: reject a resolved model that a harness manifest bans."""

from __future__ import annotations

from expression import Error, Ok

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.protocol import ResolvedProtocol
from artagon_eval_core.shell.catalog_loader import load_capability
from artagon_eval_core.shell.model_resolver import validate_model_for_capability

__all__ = ["reject_banned_models"]


def _check(harness: str, model: str) -> EvalResult[None]:
    capability = load_capability(harness)
    if isinstance(capability, Error):
        return Error(capability.error)
    return validate_model_for_capability(capability.ok, model)


def reject_banned_models(protocol: ResolvedProtocol) -> EvalResult[ResolvedProtocol]:
    """Check each arm and each explicit judge model against its harness `banned_model_regex`.

    This runs on the resolved protocol. Alias resolution, fallbacks, and `--arm-override`
    have then already produced the concrete model that the harness would receive. A banned
    model fails with `forbidden_model` (exit 2) before a manifest is frozen or a trial starts.
    """
    arm_models = tuple((arm.spec.harness, str(arm.model)) for arm in protocol.arms)
    judge_models = tuple(
        (member.harness, str(model))
        for member in protocol.judge.members()
        for model in member.model.to_list()
    )
    for harness, model in arm_models + judge_models:
        allowed = _check(harness, model)
        if isinstance(allowed, Error):
            return Error(allowed.error)
    return Ok(protocol)
