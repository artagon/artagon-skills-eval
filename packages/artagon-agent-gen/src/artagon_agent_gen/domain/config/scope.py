"""ConfigScope, WritableScope, PinnedRootId, and separated Read/Write destinations."""

from __future__ import annotations

from typing import Annotated, Literal, Protocol, runtime_checkable

from pydantic import BeforeValidator, Field, StrictBool, StrictInt, StrictStr, model_validator

from artagon_agent_gen.domain.base import FrozenModel, _reject_bool
from artagon_agent_gen.domain.harnesses.capabilities import ArtifactSurface
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.primitives import KebabSlug, OsPlatform, SafeRelPath
from artagon_agent_gen.shims.paths import collision_key


@runtime_checkable
class RootIdentity(Protocol):
    """Structural protocol matching pinned filesystem root identities (e.g. ports.PinnedRootId)."""

    @property
    def dev(self) -> int: ...

    @property
    def ino(self) -> int: ...

    @property
    def canonical_root(self) -> str: ...


class PinnedRootId(FrozenModel):
    """Domain-layer device/inode identity for a pinned filesystem root."""

    dev: Annotated[StrictInt, BeforeValidator(_reject_bool)]
    ino: Annotated[StrictInt, BeforeValidator(_reject_bool)]
    canonical_root: StrictStr = Field(min_length=1)

    @model_validator(mode="before")
    @classmethod
    def _coerce_root_identity(cls, value: object) -> object:
        if isinstance(value, cls):
            return value
        if isinstance(value, RootIdentity):
            return {
                "dev": value.dev,
                "ino": value.ino,
                "canonical_root": value.canonical_root,
            }
        return value

    @classmethod
    def from_identity(cls, root: RootIdentity) -> PinnedRootId:
        """Convert any structural RootIdentity (such as ports.filesystem.PinnedRootId)."""
        return cls(dev=root.dev, ino=root.ino, canonical_root=root.canonical_root)


class ProjectScope(FrozenModel):
    """Repository/workspace-local configuration scope."""

    kind: Literal["project"]
    shared_permissions: StrictBool = False
    trust_policy: StrictBool = False


class UserScope(FrozenModel):
    """User-global home configuration scope."""

    kind: Literal["user"]
    honor_env_overrides: StrictBool = True


class PluginStagedScope(FrozenModel):
    """Staged plugin artifact scope targeting a named plugin package."""

    kind: Literal["plugin"]
    plugin_name: KebabSlug


class CliJsonScope(FrozenModel):
    """Ephemeral CLI JSON flag payload scope (e.g. Claude `--agents`)."""

    kind: Literal["cli_json"]


class AdminScope(FrozenModel):
    """Read-only OS/enterprise managed policy scope (excluded from WritableScope)."""

    kind: Literal["admin"]
    platform: OsPlatform
    read_only: Literal[True] = True


type ConfigScope = Annotated[
    ProjectScope | UserScope | PluginStagedScope | CliJsonScope | AdminScope,
    Field(discriminator="kind"),
]

type WritableScope = Annotated[
    ProjectScope | UserScope | PluginStagedScope | CliJsonScope,
    Field(discriminator="kind"),
]


class ReadDestination(FrozenModel):
    """Read-only config target accepting all scopes including AdminScope."""

    harness: HarnessId
    surface: ArtifactSurface
    scope: ConfigScope
    rel_path: SafeRelPath


class WriteDestination(FrozenModel):
    """Confined write target rejecting AdminScope and carrying a pinned root identity."""

    harness: HarnessId
    surface: ArtifactSurface
    scope: WritableScope
    rel_path: SafeRelPath
    root_id: PinnedRootId

    def physical_key(self) -> tuple[int, int, str]:
        """Return APFS case-folded / NFC-normalized physical path collision key."""
        return collision_key(self.root_id.dev, self.root_id.ino, str(self.rel_path))


__all__ = [
    "AdminScope",
    "CliJsonScope",
    "ConfigScope",
    "PinnedRootId",
    "PluginStagedScope",
    "ProjectScope",
    "ReadDestination",
    "RootIdentity",
    "UserScope",
    "WritableScope",
    "WriteDestination",
]
