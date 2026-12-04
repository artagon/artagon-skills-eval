"""Pure harness[:model][@effort] spec parsing, model sentinels, and effort folding."""

from __future__ import annotations

import re
from collections.abc import Mapping
from types import MappingProxyType
from typing import Final, Literal, Self

from expression import NOTHING, Error, Ok, Option, Some
from pydantic import Field, model_validator

from artagon_eval_core.domain.auth import AuthConfig, SubscriptionAuth
from artagon_eval_core.domain.errors import EvalError, EvalResult, SchemaUsageError
from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.primitives import (
    MODEL_SENTINELS,
    CatalogHarnessName,
    EffortLevel,
    HarnessName,
    ModelId,
    NonEmptyStr,
    SafeId,
    static_redacted_literal,
)
from artagon_eval_core.domain.types import FrozenModel

__all__ = [
    "SUPPORTED_EFFORTS",
    "EffortSource",
    "JudgeMemberSpec",
    "JudgeSpec",
    "ModelSource",
    "ParsedHarnessSpec",
    "ResolvedModelEffort",
    "fold_effort_into_model",
    "is_model_sentinel",
    "normalize_effort",
    "parse_catalog_harness",
    "parse_harness_spec",
    "parse_optional_model_id",
]

ModelSource = Literal[
    "explicit",
    "explicit_alias",
    "env",
    "ntm_config",
    "codex_cache",
    "providers_seed",
    "cli_default",
]
EffortSource = Literal["explicit", "env", "cli_default"]

_EFFORTS: Final[Mapping[str, EffortLevel]] = MappingProxyType(
    {
        "low": "low",
        "medium": "medium",
        "high": "high",
        "xhigh": "xhigh",
        "max": "max",
        "ultra": "ultra",
    }
)
SUPPORTED_EFFORTS: Final[tuple[EffortLevel, ...]] = tuple(_EFFORTS.values())
_HARNESSES: Final[Mapping[str, CatalogHarnessName]] = MappingProxyType(
    {"claude": "claude", "codex": "codex", "agy": "agy", "copilot": "copilot", "grok": "grok"}
)
_AGY_EFFORT_SUFFIX_RE: Final[re.Pattern[str]] = re.compile(
    r"-(?:low|medium|high|xhigh|max)$", re.IGNORECASE
)
_INVALID_MODEL_CHARS_RE: Final[re.Pattern[str]] = re.compile(r"[\s\x00-\x1f\x7f]")


class ParsedHarnessSpec(FrozenModel):
    """Parsed harness[:model][@effort], harness[/model][@effort], or <harness>-<alias>[@effort]."""

    harness: CatalogHarnessName
    model: NullableOption[ModelId] = NOTHING
    effort: NullableOption[EffortLevel] = NOTHING
    alias: NullableOption[NonEmptyStr] = NOTHING


class ResolvedModelEffort(FrozenModel):
    """Resolved runtime model and effort with deterministic provenance sources."""

    harness: CatalogHarnessName
    model: NullableOption[ModelId] = NOTHING
    effort: NullableOption[EffortLevel] = NOTHING
    model_source: ModelSource
    effort_source: EffortSource


class JudgeMemberSpec(FrozenModel):
    """One judge harness/model/effort selection; auth defaults to subscription."""

    member_id: NullableOption[SafeId] = NOTHING
    harness: HarnessName
    model: NullableOption[ModelId] = NOTHING
    effort: NullableOption[EffortLevel] = NOTHING
    auth: AuthConfig = Field(default_factory=SubscriptionAuth)


class JudgeSpec(FrozenModel):
    """Disabled, single-judge (`member`), or 3..16 member `panel` judging."""

    enabled: bool = False
    member: NullableOption[JudgeMemberSpec] = NOTHING
    panel: tuple[JudgeMemberSpec, ...] = Field(default=(), max_length=16)
    rubric: NullableOption[NonEmptyStr] = NOTHING

    @model_validator(mode="after")
    def _exactly_one_mode(self) -> Self:
        if self.enabled and self.member.is_some() == bool(self.panel):
            msg = "enabled judge requires exactly one of member or panel"
            raise ValueError(msg)
        if 0 < len(self.panel) < 3:
            msg = "judge panel requires at least 3 members"
            raise ValueError(msg)
        return self

    def members(self) -> tuple[JudgeMemberSpec, ...]:
        single: tuple[JudgeMemberSpec, ...] = self.member.map(lambda m: (m,)).default_value(())
        return single + self.panel


def _usage_error(reason_code: str) -> EvalError:
    return SchemaUsageError(
        reason_code=reason_code,
        message=static_redacted_literal("Invalid harness, model, or effort specification"),
    )


def is_model_sentinel(value: str | None) -> bool:
    """Return True for None or a sentinel placeholder ('', 'default', 'auto')."""
    return value is None or value.strip().lower() in MODEL_SENTINELS


def parse_catalog_harness(raw: str) -> EvalResult[CatalogHarnessName]:
    """Validate a catalog harness name case-insensitively."""
    found = _HARNESSES.get(raw.strip().lower())
    return Error(_usage_error("unsupported_harness")) if found is None else Ok(found)


def parse_optional_model_id(raw: str | None) -> EvalResult[NullableOption[ModelId]]:
    """Map None/sentinels to Ok(NOTHING); validate concrete model ids (no whitespace/controls)."""
    if raw is None or is_model_sentinel(raw):
        return Ok(NOTHING)
    clean = raw.strip()
    if _INVALID_MODEL_CHARS_RE.search(clean):
        return Error(_usage_error("invalid_model_id"))
    return Ok(Some(clean))


def normalize_effort(effort: str | None) -> EvalResult[NullableOption[EffortLevel]]:
    """Normalize an effort token, mapping None/sentinels to Ok(NOTHING)."""
    if effort is None or is_model_sentinel(effort):
        return Ok(NOTHING)
    found = _EFFORTS.get(effort.strip().lower())
    if found is None:
        return Error(_usage_error("invalid_effort"))
    level: NullableOption[EffortLevel] = Some(found)
    return Ok(level)


def _fold_agy_model(model: str, effort: EffortLevel, known_models: tuple[str, ...]) -> str:
    clean = model.strip()
    if _AGY_EFFORT_SUFFIX_RE.search(clean):
        return _AGY_EFFORT_SUFFIX_RE.sub(f"-{effort}", clean)
    candidate = f"{clean}-{effort}".lower()
    matches = tuple(seed for seed in known_models if seed.lower() == candidate)
    return matches[0] if matches else clean


def fold_effort_into_model(
    harness: CatalogHarnessName,
    model: NullableOption[ModelId],
    effort: NullableOption[EffortLevel],
    *,
    known_models: tuple[str, ...] = (),
) -> tuple[NullableOption[ModelId], NullableOption[EffortLevel]]:
    """Fold explicit effort into Antigravity effort-suffixed model ids; identity elsewhere."""
    if harness != "agy":
        return model, effort
    match model, effort:
        case Some(model_value), Some(effort_value):
            return Some(_fold_agy_model(model_value, effort_value, known_models)), effort
        case _:
            return model, effort


def _split_trailing_effort(raw: str) -> EvalResult[tuple[str, str | None]]:
    if "@" not in raw:
        return Ok((raw, None))
    head, raw_effort = raw.rsplit("@", 1)
    if not raw_effort.strip():
        return Error(_usage_error("invalid_effort"))
    return Ok((head.strip(), raw_effort.strip()))


def _split_delimited(head: str, idx: int) -> EvalResult[tuple[str, str | None, str | None]]:
    raw_model = head[idx + 1 :].strip()
    if not raw_model:
        return Error(_usage_error("invalid_model_spec"))
    return Ok((head[:idx].strip(), raw_model, None))


def _split_hyphen_alias(head: str) -> tuple[str, str | None, str | None]:
    if head.lower() in _HARNESSES or "-" not in head:
        return head, None, None
    prefix, rest = head.split("-", 1)
    if prefix.strip().lower() not in _HARNESSES or not rest.strip():
        return head, None, None
    return prefix.strip(), None, rest.strip()


def _split_head(head: str, *, allow_slash: bool) -> EvalResult[tuple[str, str | None, str | None]]:
    colon_idx = head.find(":")
    slash_idx = head.find("/") if allow_slash else -1
    if colon_idx != -1 and (slash_idx == -1 or colon_idx < slash_idx):
        return _split_delimited(head, colon_idx)
    if slash_idx != -1:
        return _split_delimited(head, slash_idx)
    return Ok(_split_hyphen_alias(head))


def _build_spec(
    parts: tuple[str, str | None, str | None], raw_effort: str | None
) -> EvalResult[ParsedHarnessSpec]:
    raw_harness, raw_model, raw_alias = parts
    alias: Option[str] = NOTHING if is_model_sentinel(raw_alias) else Some(str(raw_alias))
    return parse_catalog_harness(raw_harness).bind(
        lambda harness: normalize_effort(raw_effort).bind(
            lambda effort: parse_optional_model_id(raw_model).map(
                lambda model: ParsedHarnessSpec(
                    harness=harness, model=model, effort=effort, alias=alias
                )
            )
        )
    )


def parse_harness_spec(raw: str, *, allow_slash: bool = True) -> EvalResult[ParsedHarnessSpec]:
    """Parse a harness spec purely; alias tokens are returned unresolved for the shell."""
    clean = raw.strip()
    if not clean:
        return Error(_usage_error("unsupported_harness"))
    return _split_trailing_effort(clean).bind(
        lambda head_effort: _split_head(head_effort[0], allow_slash=allow_slash).bind(
            lambda parts: _build_spec(parts, head_effort[1])
        )
    )
