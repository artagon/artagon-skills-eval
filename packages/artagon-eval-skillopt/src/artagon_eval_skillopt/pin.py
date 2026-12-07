"""Validate the packaged `artagon/tool-pin/v1` SkillOpt pin with zero import-time disk I/O."""

from __future__ import annotations

from importlib import resources
from typing import Annotated, Final, Literal, Self

from expression import Error, Ok
from pydantic import Field, StringConstraints, ValidationError, model_validator

from artagon_eval_core.domain.errors import EvalResult, SchemaUsageError
from artagon_eval_core.domain.primitives import (
    NonEmptyStr,
    PositiveInt,
    Sha256Hex,
    static_redacted_literal,
)
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_skillopt._common import usage

PIN_PACKAGE: Final = "artagon_eval_skillopt"
PIN_RESOURCE: Final = "skillopt_pin.json"
ISOLATED_ENTRYPOINT: Final = "artagon_eval_skillopt.isolated_main"
SLEEP_PACKAGE: Final = "skillopt_sleep"
SLEEP_CONSOLE_SCRIPT: Final = "skillopt-sleep"

# A pin file can only narrow these sets. It can never widen the allowlist or drop a refusal.
SAFE_SLEEP_SUBCOMMANDS: Final[frozenset[str]] = frozenset(("dry-run",))
HARD_REFUSED_SLEEP_TOKENS: Final[frozenset[str]] = frozenset(
    ("run", "adopt", "schedule", "--auto-adopt")
)

SriSha256 = Annotated[str, StringConstraints(pattern=r"^sha256-[A-Za-z0-9+/]{43}=$")]
HttpsUrl = Annotated[str, StringConstraints(pattern=r"^https://[^\s]+$")]


class PinArtifact(FrozenModel):
    """Public PyPI sdist identity (the Nix flake prefetch hash)."""

    url: HttpsUrl
    sha256_sri: SriSha256
    source: NonEmptyStr


class ReviewedComponent(FrozenModel):
    """Digest of the reviewed `skillopt_sleep` installed Python source tree."""

    name: NonEmptyStr
    sha256: Sha256Hex
    files: PositiveInt
    algorithm: NonEmptyStr


def _check_sleep_policy(allowed: tuple[str, ...], refused: tuple[str, ...]) -> None:
    allowed_set, refused_set = frozenset(allowed), frozenset(refused)
    if len(allowed_set) != len(allowed) or len(refused_set) != len(refused):
        msg = "Pin sleep token lists must not contain duplicates"
        raise ValueError(msg)
    if not allowed_set <= SAFE_SLEEP_SUBCOMMANDS or allowed_set & refused_set:
        msg = "Pin allowlist may contain only known read-only sleep subcommands"
        raise ValueError(msg)
    if not refused_set >= HARD_REFUSED_SLEEP_TOKENS:
        msg = "Pin refusal list must keep every mutating sleep token"
        raise ValueError(msg)


class SkillOptPin(FrozenModel):
    """Canonical `artagon/tool-pin/v1` manifest for the pinned SkillOpt 0.2.0 distribution."""

    schema_id: Literal["artagon/tool-pin/v1"] = Field(alias="schema")
    tool: Literal["skillopt"]
    package: Literal["skillopt"]
    distribution: Literal["skillopt"]
    upstream_repo: HttpsUrl
    tag: Literal["v0.2.0"]
    version: Literal["0.2.0"]
    commit: Literal["e4ea6a6771e797ef820cdd8bfea64c57e0481065"]
    license: Literal["MIT"]
    entrypoint: Literal["artagon_eval_skillopt.isolated_main"]
    sleep_entrypoint: Literal["skillopt-sleep"]
    allowed_sleep_subcommands: tuple[NonEmptyStr, ...] = Field(min_length=1)
    refused_sleep_tokens: tuple[NonEmptyStr, ...] = Field(min_length=1)
    artifact: PinArtifact
    reviewed_component: ReviewedComponent
    runtime_dependencies: tuple[NonEmptyStr, ...]
    extras_included: tuple[NonEmptyStr, ...] = ()
    backend_invoked: Literal[False]
    provider_calls: Literal[False]
    private_transcripts_read: Literal[False]

    @model_validator(mode="after")
    def _validate_policy(self) -> Self:
        _check_sleep_policy(self.allowed_sleep_subcommands, self.refused_sleep_tokens)
        return self


def _invalid_pin() -> SchemaUsageError:
    return usage(
        "invalid_skillopt_pin",
        static_redacted_literal("SkillOpt pin manifest failed validation"),
    )


def _unreadable_pin() -> SchemaUsageError:
    return usage(
        "skillopt_pin_unreadable",
        static_redacted_literal("SkillOpt pin manifest is missing or unreadable"),
    )


def parse_pin(text: str) -> EvalResult[SkillOptPin]:
    """Parse untrusted pin JSON under strict validation without echoing its content."""
    try:
        return Ok(SkillOptPin.model_validate_json(text))
    except ValidationError:
        return Error(_invalid_pin())


def read_packaged_pin_text() -> EvalResult[str]:
    """Read the package-local pin lazily through `importlib.resources`."""
    try:
        return Ok(resources.files(PIN_PACKAGE).joinpath(PIN_RESOURCE).read_text(encoding="utf-8"))
    except (OSError, UnicodeError):
        return Error(_unreadable_pin())


def load_packaged_pin() -> EvalResult[SkillOptPin]:
    """Load and validate the packaged trust anchor on demand (never at import time)."""
    return read_packaged_pin_text().bind(parse_pin).bind(_verify_reviewed_component)


def _verify_reviewed_component(pin: SkillOptPin) -> EvalResult[SkillOptPin]:
    reviewed = pin.reviewed_component
    if reviewed.files != 32 or reviewed.sha256 != (
        "9a0d3ef5d9000a4ca42eb826d18600db905909169cdcf2768d51bc7882b3886b"
    ):
        return Error(_invalid_pin())
    return Ok(pin)
