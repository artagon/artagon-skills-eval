"""Pure FCIS Protocol ports and immutable pipeline DTOs."""

from __future__ import annotations

from artagon_agent_gen.ports.emitter import (
    ArtifactEmitter,
    ConfigMergeEmitter,
    EmissionResult,
    GeneratedArtifact,
    PermissionView,
    PlannedMergeOp,
)
from artagon_agent_gen.ports.env import EnvPort, OsPlatform
from artagon_agent_gen.ports.filesystem import (
    ConfinedRoot,
    ExistingFileSnapshot,
    FilesystemPort,
    PinnedRootId,
    WriteEntry,
    WriteReport,
)
from artagon_agent_gen.ports.git import GitPort
from artagon_agent_gen.ports.templates import TemplatePort

__all__ = [
    "ArtifactEmitter",
    "ConfigMergeEmitter",
    "ConfinedRoot",
    "EmissionResult",
    "EnvPort",
    "ExistingFileSnapshot",
    "FilesystemPort",
    "GeneratedArtifact",
    "GitPort",
    "OsPlatform",
    "PermissionView",
    "PinnedRootId",
    "PlannedMergeOp",
    "TemplatePort",
    "WriteEntry",
    "WriteReport",
]
