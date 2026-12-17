"""Domain configuration scopes, destinations, merge strategies, plans, and drift models."""

from __future__ import annotations

from artagon_agent_gen.domain.config.drift import (
    DriftEntry,
    DriftKind,
    DriftReport,
    build_modified_drift_entry,
)
from artagon_agent_gen.domain.config.plan import ConfigPlan, PlannedFile
from artagon_agent_gen.domain.config.scope import (
    AdminScope,
    CliJsonScope,
    ConfigScope,
    PinnedRootId,
    PluginStagedScope,
    ProjectScope,
    ReadDestination,
    RootIdentity,
    UserScope,
    WritableScope,
    WriteDestination,
)
from artagon_agent_gen.domain.config.strategy import (
    AdditiveJsonObject,
    MergeStrategy,
    OwnedReplace,
    OwnedTomlTables,
    RefuseOverwrite,
)

__all__ = [
    "AdditiveJsonObject",
    "AdminScope",
    "CliJsonScope",
    "ConfigPlan",
    "ConfigScope",
    "DriftEntry",
    "DriftKind",
    "DriftReport",
    "MergeStrategy",
    "OwnedReplace",
    "OwnedTomlTables",
    "PinnedRootId",
    "PlannedFile",
    "PluginStagedScope",
    "ProjectScope",
    "ReadDestination",
    "RefuseOverwrite",
    "RootIdentity",
    "UserScope",
    "WritableScope",
    "WriteDestination",
    "build_modified_drift_entry",
]
