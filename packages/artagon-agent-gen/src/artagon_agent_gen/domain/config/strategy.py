"""Discriminated MergeStrategy union with structural TOML ownership and 0o600 clamping."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import AfterValidator, Field, StrictBool, StrictStr, model_validator

from artagon_agent_gen.domain.base import FrozenModel
from artagon_agent_gen.domain.primitives import FileMode, McpServerKey


def _sort_unique_server_keys(
    keys: tuple[McpServerKey, ...],
) -> tuple[McpServerKey, ...]:
    seen: dict[McpServerKey, None] = {key: None for key in sorted(keys)}
    return tuple(seen)


class OwnedReplace(FrozenModel):
    """Full atomic replacement of a tool-owned artifact file."""

    kind: Literal["owned_replace"]
    mode: FileMode = 0o644


class AdditiveJsonObject(FrozenModel):
    """Additive JSON object merge preserving unmanaged keys and clamping permissions."""

    kind: Literal["additive_json_object"]
    managed_key_path: tuple[StrictStr, ...] = Field(min_length=1)
    preserve_unmanaged: StrictBool = True
    sort_keys: StrictBool = True
    max_mode: FileMode = 0o600

    @model_validator(mode="after")
    def _validate_non_empty_segments(self) -> AdditiveJsonObject:
        if any(not seg.strip() for seg in self.managed_key_path):
            raise ValueError("JSON managed_key_path segments must not be empty")
        return self


class OwnedTomlTables(FrozenModel):
    """Structural tomlkit-AST ownership of `[mcp_servers.<managed>]` tables (no comment scans)."""

    kind: Literal["owned_toml_tables"]
    table_prefix: Literal["mcp_servers"] = "mcp_servers"
    managed_tables: Annotated[
        tuple[McpServerKey, ...],
        AfterValidator(_sort_unique_server_keys),
    ] = ()
    max_mode: FileMode = 0o600


class RefuseOverwrite(FrozenModel):
    """Create-if-missing strategy refusing overwrite unless explicitly forced."""

    kind: Literal["refuse_overwrite"]
    require_force: StrictBool = True
    mode: FileMode = 0o600


type MergeStrategy = Annotated[
    OwnedReplace | AdditiveJsonObject | OwnedTomlTables | RefuseOverwrite,
    Field(discriminator="kind"),
]

__all__ = [
    "AdditiveJsonObject",
    "MergeStrategy",
    "OwnedReplace",
    "OwnedTomlTables",
    "RefuseOverwrite",
]
