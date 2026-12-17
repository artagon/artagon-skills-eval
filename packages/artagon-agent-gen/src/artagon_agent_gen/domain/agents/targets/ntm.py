"""NTM Persona target config enforcing NTM_MAX_PART_BYTES=4096 and NTM_PROTOCOL_LINT_RE."""

from __future__ import annotations

import re
from typing import Annotated, Final, Literal

from pydantic import (
    AfterValidator,
    BeforeValidator,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    model_validator,
)

from artagon_agent_gen.domain.agents.targets.claude import EffortLevel
from artagon_agent_gen.domain.base import FiniteFloat, FrozenBase, _reject_bool
from artagon_agent_gen.domain.collections import PersistentMap, pmap_empty
from artagon_agent_gen.domain.primitives import (
    KebabSlug,
    NonEmptyPrompt,
    SafeRelPath,
    SafeText,
    SingleLineDescription,
)
from artagon_agent_gen.shims.constants import NTM_MAX_PART_BYTES, NTM_PROTOCOL_LINT_RE

NTM_ROLE_SCHEMA_PATTERN: Final[str] = r"^[a-z][a-z0-9-]{0,31}$"
NTM_VAR_SCHEMA_PATTERN: Final[str] = r"^[a-z][a-z0-9_]{0,31}$"
NTM_MODEL_SCHEMA_PATTERN: Final[str] = r"^[A-Za-z0-9._@:-]{1,64}$"
_NTM_ROLE_RE: Final[re.Pattern[str]] = re.compile(r"\A[a-z][a-z0-9-]{0,31}\Z")

type NtmCliKey = Literal["cc", "cod", "agy", "agyx", "cop"]
type NtmAgentType = Literal["claude", "codex", "agy", "agyx", "cop"]
type NtmLaneCount = Annotated[StrictInt, BeforeValidator(_reject_bool), Field(ge=1, le=4)]
type NtmPartBytesCap = Annotated[
    StrictInt,
    BeforeValidator(_reject_bool),
    Field(ge=64, le=NTM_MAX_PART_BYTES),
]
type NtmTemperature = Annotated[FiniteFloat, Field(ge=0.0, le=2.0)]


def _reject_reserved_ntm_role(value: str) -> str:
    if value == "none":
        raise ValueError("NTM role slug 'none' is reserved")
    return value


type NtmRoleSlug = Annotated[
    StrictStr,
    Field(min_length=1, max_length=32, pattern=NTM_ROLE_SCHEMA_PATTERN),
    AfterValidator(_reject_reserved_ntm_role),
]
type NtmVarName = Annotated[
    StrictStr,
    Field(min_length=1, max_length=32, pattern=NTM_VAR_SCHEMA_PATTERN),
]
type NtmModelId = Annotated[
    StrictStr,
    Field(min_length=1, max_length=64, pattern=NTM_MODEL_SCHEMA_PATTERN),
]


def _empty_ntm_vars() -> PersistentMap[NtmVarName, SafeText]:
    return pmap_empty()


def validate_ntm_role_slug(slug: str) -> None:
    """Validate that an effective NTM persona role slug satisfies Stage-1 constraints."""
    if slug == "none" or _NTM_ROLE_RE.fullmatch(slug) is None:
        raise ValueError("NTM role slug must match ^[a-z][a-z0-9-]{0,31}$ and must not be 'none'")


def validate_ntm_body_text(
    text: str,
    *,
    max_part_bytes: int = NTM_MAX_PART_BYTES,
    check_byte_cap: bool = True,
) -> None:
    """Enforce NTM_PROTOCOL_LINT_RE and NTM_MAX_PART_BYTES on persona prompt text."""
    if NTM_PROTOCOL_LINT_RE.search(text) is not None:
        raise ValueError("Shared role body contains forbidden NTM transport token")
    if check_byte_cap and len(text.encode("utf-8")) > max_part_bytes:
        raise ValueError("NTM persona part exceeds max_part_bytes byte cap")


class NtmLanesDefaults(FrozenBase):
    """Optional Stage-1 ntm-personas/v1 manifest lane defaults."""

    key: NtmCliKey = "cc"
    count: NtmLaneCount = 1
    model: NtmModelId | None = None
    vars: PersistentMap[NtmVarName, SafeText] = Field(default_factory=_empty_ntm_vars)
    append_texts: tuple[NonEmptyPrompt, ...] = ()

    @model_validator(mode="after")
    def _validate_lane_invariants(self) -> NtmLanesDefaults:
        if self.key == "agy" and self.model is not None:
            raise ValueError("NTM agy lane pins model automatically; omit lanes_defaults.model")
        for text in self.append_texts:
            validate_ntm_body_text(text, check_byte_cap=False)
        return self


class NtmPersonaConfig(FrozenBase):
    """NTM Persona compiler configuration for Stage-1 .md parts and native personas.toml."""

    emit_part: StrictBool = True
    emit_native_toml: StrictBool = True
    role_slug: NtmRoleSlug | None = None
    extends: SingleLineDescription | None = "swarm-member"
    native_name: SingleLineDescription | None = None
    agent_type: NtmAgentType | None = None
    model: NtmModelId | None = None
    tags: tuple[SingleLineDescription, ...] = ("swarm",)
    temperature: NtmTemperature | None = None
    reasoning_effort: EffortLevel | None = None
    context_files: tuple[SafeRelPath, ...] = ()
    focus_patterns: tuple[SingleLineDescription, ...] = ()
    persona_sets: tuple[KebabSlug, ...] = ()
    allow_round_report_writes: StrictBool = True
    lanes_defaults: NtmLanesDefaults | None = None
    max_part_bytes: NtmPartBytesCap = NTM_MAX_PART_BYTES
    description_override: SingleLineDescription | None = None
    part_output_path: SafeRelPath | None = None
    native_toml_path: SafeRelPath | None = None

    @model_validator(mode="after")
    def _validate_ntm_fields(self) -> NtmPersonaConfig:
        if self.agent_type == "agy" and self.model is not None:
            raise ValueError("NTM agent_type='agy' pins model automatically; omit model")
        return self


class NtmPersonaSetDef(FrozenBase):
    """Bundle-level [[persona_sets]] declaration for native NTM personas.toml."""

    name: KebabSlug
    description: SingleLineDescription
    personas: tuple[SingleLineDescription, ...] = Field(min_length=1)


__all__ = [
    "NTM_MAX_PART_BYTES",
    "NTM_MODEL_SCHEMA_PATTERN",
    "NTM_PROTOCOL_LINT_RE",
    "NTM_ROLE_SCHEMA_PATTERN",
    "NTM_VAR_SCHEMA_PATTERN",
    "NtmAgentType",
    "NtmCliKey",
    "NtmLaneCount",
    "NtmLanesDefaults",
    "NtmModelId",
    "NtmPartBytesCap",
    "NtmPersonaConfig",
    "NtmPersonaSetDef",
    "NtmRoleSlug",
    "NtmTemperature",
    "NtmVarName",
    "validate_ntm_body_text",
    "validate_ntm_role_slug",
]
