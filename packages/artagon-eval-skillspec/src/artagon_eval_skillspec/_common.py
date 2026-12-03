"""Adapter-edge helpers: repo-root derivation, host probes, digests, and typed error factories."""

from __future__ import annotations

import hashlib
import os
import platform
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Final, assert_never

from rpds import HashTrieMap

from artagon_eval_core.domain.errors import (
    AdapterUnavailableError,
    BillingGuardError,
    CliUsageError,
    CredentialUnavailableError,
    EvalError,
    GateRejectedError,
    IsolationTamperError,
    MultiplexerError,
    QuotaCensoredError,
    SchemaUsageError,
    SplitDataError,
    VerifierCassetteError,
)
from artagon_eval_core.domain.primitives import ConfinedScratchPath, RedactedStr, Sha256Hex
from artagon_eval_core.domain.types import PersistentMap
from artagon_eval_core.runtime.latch import CampaignAbortLatch

type EnvProvider = Callable[[], Mapping[str, str]]
type PlatformProvider = Callable[[], str]

_MACHINE_ALIASES: Final[Mapping[str, str]] = MappingProxyType(
    {"aarch64": "arm64", "amd64": "x86_64"}
)


def repo_root_of(run_dir: ConfinedScratchPath) -> Path:
    """Return the repo root proven by `<repo_root>/scratch/skill-eval/<run_id>` confinement."""
    return run_dir.path.parent.parent.parent


def host_environment() -> PersistentMap[str, str]:
    """Snapshot the host environment at call time (never at import time)."""
    return HashTrieMap(dict(os.environ))


def host_platform_key() -> str:
    """Return the pin artifact key for this host, such as `darwin-arm64`."""
    machine = platform.machine().lower()
    return f"{sys.platform}-{_MACHINE_ALIASES.get(machine, machine)}"


def sha256_text(text: str) -> Sha256Hex:
    """Digest the UTF-8 bytes of a text file body (equal to `sha256sum` of the file)."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def trip_if_fatal(latch: CampaignAbortLatch, error: EvalError) -> None:
    """Trip the abort latch for campaign-fatal failures only.

    Credential, billing, isolation, cassette, and quota failures abort the campaign.
    Usage, split-data, and adapter-availability failures stay local to this call.
    """
    match error:
        case (
            CredentialUnavailableError()
            | BillingGuardError()
            | IsolationTamperError()
            | VerifierCassetteError()
            | QuotaCensoredError()
        ):
            latch.trip(error)
            return
        case (
            GateRejectedError()
            | SchemaUsageError()
            | MultiplexerError()
            | CliUsageError()
            | SplitDataError()
            | AdapterUnavailableError()
        ):
            return
    assert_never(error)


def tamper(reason_code: str, message: RedactedStr) -> IsolationTamperError:
    return IsolationTamperError(reason_code=reason_code, message=message)


def usage(reason_code: str, message: RedactedStr) -> SchemaUsageError:
    return SchemaUsageError(reason_code=reason_code, message=message)


def split_error(reason_code: str, message: RedactedStr) -> SplitDataError:
    return SplitDataError(reason_code=reason_code, message=message)


def unavailable(reason_code: str, message: RedactedStr) -> AdapterUnavailableError:
    return AdapterUnavailableError(
        reason_code=reason_code,
        message=message,
        adapter_name="skillspec",
        install_extra="skillspec",
    )
