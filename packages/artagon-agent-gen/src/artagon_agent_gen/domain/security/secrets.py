"""Typed secret reference vs literal secret union (zero default on discriminator tag)."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import AfterValidator, Field, SecretStr

from artagon_agent_gen.domain.base import FrozenBase
from artagon_agent_gen.domain.primitives import EnvVarName
from artagon_agent_gen.shims.paths import check_no_control_or_surrogate


def _validate_secret_str(value: SecretStr) -> SecretStr:
    raw = value.get_secret_value()
    if not raw:
        raise ValueError("Literal secret value must not be empty")
    check_no_control_or_surrogate(raw, allow_lf_tab=False)
    return value


class EnvRefValue(FrozenBase):
    """Reference to a secret supplied via an environment variable name."""

    kind: Literal["env_ref"]
    env_var: EnvVarName


class LiteralSecretValue(FrozenBase):
    """Inline literal secret value (forbidden in ProjectScope; masked in repr/dumps)."""

    kind: Literal["literal_secret"]
    value: Annotated[SecretStr, Field(min_length=1), AfterValidator(_validate_secret_str)]


type McpSecretOrRef = Annotated[
    EnvRefValue | LiteralSecretValue,
    Field(discriminator="kind"),
]

__all__ = [
    "EnvRefValue",
    "LiteralSecretValue",
    "McpSecretOrRef",
]
