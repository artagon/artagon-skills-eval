"""Adapter-edge helpers: repo-root derivation, host probes, digests, and typed error factories."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Final, assert_never

from expression import Error, Ok
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import (
    AdapterUnavailableError,
    BillingGuardError,
    CliUsageError,
    CredentialUnavailableError,
    EvalError,
    EvalResult,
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

ADAPTER_NAME: Final = "skillopt"
INSTALL_EXTRA: Final = "skillopt"

type EnvProvider = Callable[[], Mapping[str, str]]


def repo_root_of(run_dir: ConfinedScratchPath) -> Path:
    """Return the repo root proven by `<repo_root>/scratch/skill-eval/<run_id>` confinement."""
    return run_dir.path.parent.parent.parent


def host_environment() -> PersistentMap[str, str]:
    """Snapshot the host environment at call time (never at import time)."""
    return HashTrieMap(dict(os.environ))


def sha256_bytes(data: bytes) -> Sha256Hex:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> Sha256Hex:
    """Digest the UTF-8 bytes of a text body (equal to `sha256sum` of the file)."""
    return sha256_bytes(text.encode("utf-8"))


def traverse[T, U](
    items: Iterable[T], step: Callable[[T], EvalResult[U]]
) -> EvalResult[tuple[U, ...]]:
    """Apply a fallible step to every item and stop at the first error."""
    collected: list[U] = []
    for item in items:
        result = step(item)
        if isinstance(result, Error):
            return Error(result.error)
        collected.append(result.ok)
    return Ok(tuple(collected))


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


def process_failed(reason_code: str, message: RedactedStr) -> VerifierCassetteError:
    return VerifierCassetteError(reason_code=reason_code, message=message)


def quota_censored(reason_code: str, message: RedactedStr) -> QuotaCensoredError:
    return QuotaCensoredError(reason_code=reason_code, message=message)


def unavailable(reason_code: str, message: RedactedStr) -> AdapterUnavailableError:
    return AdapterUnavailableError(
        reason_code=reason_code,
        message=message,
        adapter_name=ADAPTER_NAME,
        install_extra=INSTALL_EXTRA,
    )
