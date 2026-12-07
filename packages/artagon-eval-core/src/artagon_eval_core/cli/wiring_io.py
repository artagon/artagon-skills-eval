"""Private trace-file loading and 0600 HMAC key custody helpers for CLI wiring."""

from __future__ import annotations

import errno
import hmac
import os
import stat
import string
from pathlib import Path
from typing import Final

from expression import Error, Ok
from pydantic import TypeAdapter, ValidationError
from rpds import HashTrieMap

from artagon_eval_core.cli.overlays import read_wire
from artagon_eval_core.cli.services import invalid
from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import (
    CampaignId,
    HmacKeyId,
    RedactedJsonValue,
    Sha256Hex,
    SkillId,
    TaskId,
    TaskSplit,
)
from artagon_eval_core.domain.trace_models import FourLayerTrialTrace
from artagon_eval_core.domain.types import JsonValue
from artagon_eval_core.ports import effects as fx
from artagon_eval_core.shell.custody_fs import tamper

__all__ = ["CustodyPair", "load_campaign_traces", "load_hmac_custody"]

type CustodyPair = tuple[fx.HmacCustodyPort | None, HmacKeyId | None]
_TRACE_JSON: TypeAdapter[JsonValue] = TypeAdapter(JsonValue)
_KEY_OPEN_FLAGS: Final[int] = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_KEY_MISSING_ERRNOS: Final[frozenset[int]] = frozenset({errno.ENOENT, errno.ENOTDIR})
_KEY_MAX_BYTES: Final[int] = 256
_KEY_HEX_DIGITS: Final[int] = 64
_KEY_MIN_DISTINCT_BYTES: Final[int] = 8


def _thaw_redacted(value: RedactedJsonValue) -> object:
    if isinstance(value, HashTrieMap):
        return {k: _thaw_redacted(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return tuple(_thaw_redacted(item) for item in value)
    return value


def _load_trace_file(
    path: Path, scrubber: fx.SecretScrubberPort
) -> EvalResult[FourLayerTrialTrace]:
    try:
        parsed = _TRACE_JSON.validate_json(read_wire(path))
        scrubbed = scrubber.scrub_json(parsed)
        return Ok(FourLayerTrialTrace.model_validate(_thaw_redacted(scrubbed)))
    except (OSError, ValidationError, ValueError, TypeError, RecursionError):
        return Error(invalid("invalid_trace_file"))


def load_campaign_traces(
    campaign_dir: Path,
    scrubber: fx.SecretScrubberPort,
    *,
    arm: str | None = None,
    require_dir: bool = False,
) -> EvalResult[tuple[FourLayerTrialTrace, ...]]:
    """Read and re-scrub 4-layer traces from `<campaign_dir>/trials/*/trace/trace.json`.

    `require_dir` fails closed (`campaign_dir_missing`, exit 2) when the campaign directory
    does not exist, so an export of a mistyped path cannot succeed with zero traces.
    """
    if require_dir and not campaign_dir.is_dir():
        return Error(invalid("campaign_dir_missing"))
    trials_dir = campaign_dir / "trials"
    if not trials_dir.is_dir():
        return Ok(())
    traces: list[FourLayerTrialTrace] = []
    for path in sorted(trials_dir.glob("*/trace/trace.json")):
        loaded = _load_trace_file(path, scrubber)
        if isinstance(loaded, Error):
            return Error(loaded.error)
        if arm is None or loaded.ok.trial.arm_id == arm:
            traces.append(loaded.ok)
    return Ok(tuple(traces))


class _FileHmacCustody(fx.HmacCustodyPort):
    """Read-only HMAC signer backed by a single private 0600 hex key file."""

    def __init__(self, key: bytes) -> None:
        self._key = key

    def mint_campaign_key(self, campaign_id: CampaignId) -> EvalResult[HmacKeyId]:
        return Ok(HmacKeyId(campaign_id))

    def sign_canonical_payload(
        self, key_id: HmacKeyId, canonical_bytes: bytes
    ) -> EvalResult[Sha256Hex]:
        del key_id
        return Ok(hmac.digest(self._key, canonical_bytes, "sha256").hex())

    def verify_canonical_payload(
        self, key_id: HmacKeyId, canonical_bytes: bytes, expected_tag: Sha256Hex
    ) -> EvalResult[None]:
        del key_id
        actual = hmac.digest(self._key, canonical_bytes, "sha256").hex()
        if hmac.compare_digest(actual.encode(), expected_tag.encode()):
            return Ok(None)
        return Error(tamper("invalid_hmac_tag"))

    def sign_provenance(
        self, key_id: HmacKeyId, *, task_id: TaskId, split: TaskSplit, payload_sha256: Sha256Hex
    ) -> EvalResult[fx.ProvenanceTag]:
        del key_id, task_id, split, payload_sha256
        return Error(tamper("file_custody_readonly"))

    def verify_provenance(
        self,
        key_id: HmacKeyId,
        *,
        header_line: str,
        task_id: TaskId,
        split: TaskSplit,
        payload_sha256: Sha256Hex,
        allow_test: bool = False,
    ) -> EvalResult[fx.ProvenanceTag]:
        del key_id, header_line, task_id, split, payload_sha256, allow_test
        return Error(tamper("file_custody_readonly"))

    def increment_holdout_ledger(
        self,
        *,
        skill_id: SkillId,
        test_digest: Sha256Hex,
        allow_holdout_reuse: bool,
        max_calls_before_reuse: int = 3,
    ) -> EvalResult[fx.HoldoutLedgerUpdate]:
        del skill_id, test_digest, allow_holdout_reuse, max_calls_before_reuse
        return Error(tamper("file_custody_readonly"))


def _decode_hmac_key(raw: bytes) -> EvalResult[CustodyPair]:
    """Accept exactly 64 hex digits (32 bytes); reject a key with fewer than 8 distinct bytes."""
    try:
        text = raw.decode("ascii").strip()
    except UnicodeDecodeError:
        return Error(tamper("invalid_hmac_key"))
    if len(text) != _KEY_HEX_DIGITS or not all(ch in string.hexdigits for ch in text):
        return Error(tamper("invalid_hmac_key"))
    key = bytes.fromhex(text)
    if len(set(key)) < _KEY_MIN_DISTINCT_BYTES:
        return Error(tamper("hmac_key_low_entropy"))
    return Ok((_FileHmacCustody(key), HmacKeyId("export-key")))


def _is_private_key_file(info: os.stat_result) -> bool:
    """One-link regular file that only its owner, this process's user, can read or write."""
    return (
        stat.S_ISREG(info.st_mode)
        and (stat.S_IMODE(info.st_mode) & 0o177) == 0
        and info.st_uid == os.getuid()
        and info.st_nlink == 1
    )


def _read_key_fd(fd: int) -> EvalResult[bytes]:
    """Check and read the same open descriptor, so the checked file is the file that is read."""
    try:
        info = os.fstat(fd)
        if not _is_private_key_file(info):
            return Error(tamper("hmac_key_permissions"))
        if info.st_size > _KEY_MAX_BYTES:
            return Error(tamper("invalid_hmac_key"))
        raw = os.read(fd, _KEY_MAX_BYTES + 1)
    except OSError:
        return Error(tamper("hmac_key_permissions"))
    return Ok(raw) if len(raw) <= _KEY_MAX_BYTES else Error(tamper("invalid_hmac_key"))


def load_hmac_custody(fs: fx.FilesystemPort, key_file: Path | None) -> EvalResult[CustodyPair]:
    """Open the key file once without following a link, verify it, and build a read-only signer.

    `O_NONBLOCK` stops a FIFO from blocking the open. `fs` is kept for call compatibility.
    """
    del fs
    if key_file is None:
        return Ok((None, None))
    try:
        fd = os.open(key_file, _KEY_OPEN_FLAGS)
    except OSError as exc:
        missing = exc.errno in _KEY_MISSING_ERRNOS  # `ELOOP`/`EMLINK` (a link) is not "missing"
        return Error(tamper("hmac_key_missing" if missing else "hmac_key_permissions"))
    except ValueError:  # embedded NUL in the path
        return Error(tamper("hmac_key_missing"))
    try:
        return _read_key_fd(fd).bind(_decode_hmac_key)
    finally:
        os.close(fd)
