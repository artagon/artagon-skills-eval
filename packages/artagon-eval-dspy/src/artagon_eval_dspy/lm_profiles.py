"""Tool-free subscription CLI argv profiles and the billing-checked argv builder."""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Final, Literal

from expression import NOTHING, Error, Ok, Option, Some

from artagon_eval_core.domain.billing import is_forbidden_subscription_arg
from artagon_eval_core.domain.errors import BillingGuardError, EvalResult, SchemaUsageError
from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.model_spec import fold_effort_into_model
from artagon_eval_core.domain.primitives import (
    EffortLevel,
    HarnessName,
    ModelId,
    PositiveFloat,
    static_redacted_literal,
)
from artagon_eval_core.domain.types import FrozenModel

__all__ = ["LM_CLI_PROFILES", "LmCliProfile", "LmEngineConfig", "build_lm_argv"]

_AGY_EFFORT_SUFFIX = re.compile(r"-(?:low|medium|high|xhigh|max)$", re.IGNORECASE)


class LmCliProfile(FrozenModel):
    """Tool-free reflection invocation for one subscription CLI (mirrors `reflect_no_tools`)."""

    binary: str
    head: tuple[str, ...]
    prompt_via: Literal["stdin", "flag"]
    prompt_flag: str = "-p"
    tail: tuple[str, ...] = ()
    model_flag: str
    effort_flag: NullableOption[str] = NOTHING


LM_CLI_PROFILES: Final[Mapping[HarnessName, LmCliProfile]] = MappingProxyType(
    {
        "claude": LmCliProfile(
            binary="claude",
            head=(
                "-p",
                "--output-format",
                "stream-json",
                "--verbose",
                "--tools",
                "",
                "--no-session-persistence",
                "--strict-mcp-config",
            ),
            prompt_via="stdin",
            model_flag="--model",
            effort_flag=Some("--effort"),
        ),
        "codex": LmCliProfile(
            binary="codex",
            head=(
                "exec",
                "--json",
                "--skip-git-repo-check",
                "--ephemeral",
                "--disable",
                "shell_tool",
            ),
            prompt_via="stdin",
            tail=("-",),
            model_flag="-m",
        ),
        "copilot": LmCliProfile(
            binary="copilot",
            head=(
                "--output-format",
                "json",
                "--available-tools",
                "",
                "--disable-builtin-mcps",
                "--disable-client-telemetry",
                "--no-auto-update",
                "--no-ask-user",
            ),
            prompt_via="flag",
            model_flag="--model",
            effort_flag=Some("--reasoning-effort"),
        ),
        "agy": LmCliProfile(
            binary="agy",
            head=(
                "--output-format",
                "stream-json",
                "--disable-slash-commands",
                "--agent",
                "evo-text",
            ),
            prompt_via="flag",
            model_flag="--model",
            effort_flag=Some("--effort"),
        ),
    }
)


class LmEngineConfig(FrozenModel):
    harness: HarnessName
    cwd: Path
    model: NullableOption[ModelId] = NOTHING
    effort: NullableOption[EffortLevel] = NOTHING
    timeout_seconds: PositiveFloat = 600.0


def _flag_pair(flag: Option[str], value: Option[str]) -> tuple[str, ...]:
    match flag, value:
        case Some(name), Some(text):
            return (name, text)
        case _:
            return ()


def build_lm_argv(
    config: LmEngineConfig, prompt: str
) -> EvalResult[tuple[tuple[str, ...], Option[str]]]:
    """Return `(argv, stdin)`; rejects NUL prompts and any billing-bypass control token."""
    if not prompt.strip() or "\0" in prompt:
        return Error(
            SchemaUsageError(
                reason_code="invalid_lm_prompt",
                message=static_redacted_literal("Invalid subscription LM prompt"),
            )
        )
    profile = LM_CLI_PROFILES[config.harness]
    model, effort = fold_effort_into_model(config.harness, config.model, config.effort)
    if model.is_some() and model.value.startswith("-"):
        return Error(
            SchemaUsageError(
                reason_code="invalid_model_id",
                message=static_redacted_literal("Invalid subscription LM model"),
            )
        )
    if config.harness == "agy" and model.map(
        lambda value: bool(_AGY_EFFORT_SUFFIX.search(value))
    ).default_value(False):
        effort = NOTHING
    control = (
        *profile.head,
        *_flag_pair(Some(profile.model_flag), model),
        *_flag_pair(profile.effort_flag, effort),
    )
    if any(is_forbidden_subscription_arg(token) for token in control):
        return Error(
            BillingGuardError(
                reason_code="forbidden_subscription_arg",
                message=static_redacted_literal("Subscription LM argv carries a billing bypass"),
            )
        )
    if profile.prompt_via == "stdin":
        return Ok(((profile.binary, *control, *profile.tail), Some(prompt)))
    return Ok(((profile.binary, *control, profile.prompt_flag, prompt, *profile.tail), NOTHING))
