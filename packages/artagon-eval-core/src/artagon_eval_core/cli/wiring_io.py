"""Private trace-file loading and 0600 HMAC key custody helpers for CLI wiring."""

from __future__ import annotations

import hmac
import os
import stat
from pathlib import Path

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
    campaign_dir: Path, scrubber: fx.SecretScrubberPort, *, arm: str | None = None
) -> EvalResult[tuple[FourLayerTrialTrace, ...]]:
    """Read and re-scrub 4-layer traces from `<campaign_dir>/trials/*/trace/trace.json`."""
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
    try:
        key = bytes.fromhex(raw.decode("ascii").strip())
    except (UnicodeDecodeError, ValueError):
        return Error(tamper("invalid_hmac_key"))
    if len(key) != 32:
        return Error(tamper("invalid_hmac_key"))
    return Ok((_FileHmacCustody(key), HmacKeyId("export-key")))


def load_hmac_custody(fs: fx.FilesystemPort, key_file: Path | None) -> EvalResult[CustodyPair]:
    """Verify 0600 regular key file and build a read-only HMAC signer."""
    if key_file is None:
        return Ok((None, None))
    try:
        info = os.lstat(key_file)
    except OSError:
        return Error(tamper("hmac_key_missing"))
    if not stat.S_ISREG(info.st_mode) or (stat.S_IMODE(info.st_mode) & 0o177) != 0:
        return Error(tamper("hmac_key_permissions"))
    return fs.read_regular_bytes(key_file, max_bytes=256).bind(_decode_hmac_key)
