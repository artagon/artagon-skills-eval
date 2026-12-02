"""Artifact, lane, and per-case result parts of the promoted skill-eval result contract."""

from __future__ import annotations

from collections import Counter
from typing import Annotated, Final, Literal, Self

from pydantic import StringConstraints, field_validator, model_validator

from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.primitives import (
    CatalogHarnessName,
    ModelId,
    Sha256Hex,
    UnitFloat,
)
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_skills.contracts._common import ProvenanceToken, coerce_model_token

__all__ = [
    "UNKNOWN_PROVENANCE_TOKENS",
    "ArtifactRef",
    "CaseResult",
    "LaneCli",
    "LaneKey",
    "LaneRecord",
    "PluginName",
]

LaneKey = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,79}$")]
PluginName = Annotated[str, StringConstraints(pattern=r"^artagon-[a-z0-9]+(?:-[a-z0-9]+)*$")]
ArtifactRefText = Annotated[
    str,
    StringConstraints(
        min_length=1, max_length=300, pattern=r"^(?:symbolic:)?[A-Za-z0-9][A-Za-z0-9._/-]*$"
    ),
]
# Mirrors the canonical kimi-free schema lane `cli` enum; `kimi` is never representable.
type LaneCli = CatalogHarnessName | Literal["opencode", "other"]

UNKNOWN_PROVENANCE_TOKENS: Final[frozenset[str]] = frozenset(
    {"unknown", "unverified", "unspecified", "unset", "none", "n/a", "not-observed"}
)
_SENSITIVE_NAMES: Final[frozenset[str]] = frozenset(
    {
        "credentials",
        "credentials.json",
        "auth.json",
        "auth.toml",
        "tokens.json",
        "token.json",
        "secrets.json",
        "id_rsa",
        "id_ed25519",
    }
)
_SENSITIVE_SUFFIXES: Final[tuple[str, ...]] = (".pem", ".key", ".p12", ".pfx")


def _unsafe_part(part: str) -> bool:
    folded = part.casefold()
    return (
        not part
        or part.startswith(".")
        or folded in _SENSITIVE_NAMES
        or folded.endswith(_SENSITIVE_SUFFIXES)
    )


class ArtifactRef(FrozenModel):
    """Confined project-relative path or opaque `symbolic:` evidence id bound to a digest."""

    ref: ArtifactRefText
    sha256: Sha256Hex

    @model_validator(mode="after")
    def _safe_reference(self) -> Self:
        if any(_unsafe_part(part) for part in self.name().split("/")):
            msg = "unsafe evidence reference"
            raise ValueError(msg)
        return self

    def is_symbolic(self) -> bool:
        return self.ref.startswith("symbolic:")

    def name(self) -> str:
        return self.ref.removeprefix("symbolic:")


class LaneRecord(FrozenModel):
    """Lane attribution; model sentinels ('', 'default', 'auto') parse to NOTHING."""

    cli: NullableOption[LaneCli]
    requested_model: NullableOption[ModelId]
    observed_model: NullableOption[ModelId]

    @field_validator("requested_model", "observed_model", mode="before")
    @classmethod
    def _map_model_sentinels(cls, value: object) -> object:
        return coerce_model_token(value)


class CaseResult(FrozenModel):
    case_id: ProvenanceToken
    passed: bool
    score: UnitFloat
    evidence_refs: tuple[ArtifactRef, ...] = ()

    @model_validator(mode="after")
    def _unique_refs(self) -> Self:
        if any(count > 1 for count in Counter(self.evidence_refs).values()):
            msg = "duplicate evidence reference"
            raise ValueError(msg)
        return self
