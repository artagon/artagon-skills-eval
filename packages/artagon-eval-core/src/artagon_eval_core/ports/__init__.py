"""Typed Effect Protocol ports and deterministic in-memory fakes."""

from __future__ import annotations

from artagon_eval_core.ports.custody import (
    FakeHmacCustodyPort,
    HmacCustodyPort,
    HoldoutLedgerUpdate,
    ProvenanceTag,
)
from artagon_eval_core.ports.fakes import (
    FakeClockPort,
    FakeKeyringPort,
    FakePortsBundle,
    FakeSecretScrubberPort,
    FakeSubprocessPort,
    FakeTelemetrySinkPort,
    make_fake_runtime_deps,
)
from artagon_eval_core.ports.filesystem import FakeFilesystemPort, FilesystemPort
from artagon_eval_core.ports.keyring import (
    KeyringPort,
    KeyringProjectionLease,
    KeyringProjectionSpec,
)
from artagon_eval_core.ports.scrubber import SecretScrubberPort
from artagon_eval_core.ports.subprocess import (
    ClockPort,
    SubprocessPort,
    SubprocessRequest,
    SubprocessResult,
)
from artagon_eval_core.ports.telemetry import (
    CompactionReceipt,
    SqlQueryResult,
    TelemetrySinkPort,
    TrialTraceSummary,
)

__all__ = [
    "ClockPort",
    "CompactionReceipt",
    "FakeClockPort",
    "FakeFilesystemPort",
    "FakeHmacCustodyPort",
    "FakeKeyringPort",
    "FakePortsBundle",
    "FakeSecretScrubberPort",
    "FakeSubprocessPort",
    "FakeTelemetrySinkPort",
    "FilesystemPort",
    "HmacCustodyPort",
    "HoldoutLedgerUpdate",
    "KeyringPort",
    "KeyringProjectionLease",
    "KeyringProjectionSpec",
    "ProvenanceTag",
    "SecretScrubberPort",
    "SqlQueryResult",
    "SubprocessPort",
    "SubprocessRequest",
    "SubprocessResult",
    "TelemetrySinkPort",
    "TrialTraceSummary",
    "make_fake_runtime_deps",
]
