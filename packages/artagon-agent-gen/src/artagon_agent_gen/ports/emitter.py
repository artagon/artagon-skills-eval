"""Split pure emitter Protocol ports for full-file artifacts and config merge planning."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

from artagon_agent_gen.domain.primitives import FileMode, SafeRelPath
from artagon_agent_gen.ports.filesystem import ExistingFileSnapshot
from artagon_agent_gen.ports.templates import TemplatePort


@dataclass(frozen=True, slots=True, kw_only=True)
class GeneratedArtifact:
    """Single deterministic emitted file artifact (LF-only bytes)."""

    rel_path: SafeRelPath
    content: bytes
    mode: FileMode = 0o644
    is_secret_bearing: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class EmissionResult:
    """Immutable output envelope from an ArtifactEmitter."""

    artifacts: tuple[GeneratedArtifact, ...] = ()
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class PermissionView:
    """Read-only derived permission snapshot injected into config merge planners."""

    allow: tuple[str, ...] = ()
    ask: tuple[str, ...] = ()
    deny: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class PlannedMergeOp:
    """Single planned file merge operation produced without performing disk I/O."""

    rel_path: SafeRelPath
    strategy_kind: str
    payload: bytes
    mode: FileMode = 0o600
    is_secret_bearing: bool = False


class ArtifactEmitter[SpecT, MetaT](Protocol):
    """Pure full-file artifact compiler port parameterized by spec and extracted metadata."""

    @property
    def harness(self) -> str: ...

    @property
    def surface(self) -> str: ...

    def extract_meta(self, spec: SpecT) -> MetaT: ...

    def emit(
        self,
        spec: SpecT,
        meta: MetaT,
        *,
        templates: TemplatePort,
    ) -> EmissionResult: ...


class ConfigMergeEmitter[SpecT](Protocol):
    """Pure config merge planner port receiving pre-read snapshots and permissions."""

    @property
    def harness(self) -> str: ...

    @property
    def surface(self) -> str: ...

    def plan(
        self,
        spec: SpecT,
        snapshots: Mapping[SafeRelPath, ExistingFileSnapshot],
        permissions: PermissionView,
    ) -> tuple[PlannedMergeOp, ...]: ...


__all__ = [
    "ArtifactEmitter",
    "ConfigMergeEmitter",
    "EmissionResult",
    "GeneratedArtifact",
    "PermissionView",
    "PlannedMergeOp",
]
