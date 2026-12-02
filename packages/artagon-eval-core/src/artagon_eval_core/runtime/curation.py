"""Quarantine and authenticate the entire record before exposing a curated batch."""

from __future__ import annotations

from typing import Literal

from expression import Error, Ok
from pydantic import TypeAdapter, ValidationError

from artagon_eval_core.domain.errors import EvalResult, IsolationTamperError, SplitDataError
from artagon_eval_core.domain.primitives import (
    HmacKeyId,
    NonEmptyStr,
    RedactedJsonValue,
    static_redacted_literal,
)
from artagon_eval_core.domain.splits import SafeTaskId, normalize_task_split
from artagon_eval_core.domain.types import FrozenModel, JsonValue, PersistentMap
from artagon_eval_core.ports.custody import HmacCustodyPort
from artagon_eval_core.ports.scrubber import SecretScrubberPort
from artagon_eval_core.runtime.jcs import jcs_sha256


class CuratedRecord(FrozenModel):
    task_id: SafeTaskId
    split: Literal["train", "val"]
    payload: PersistentMap[str, JsonValue]
    provenance_header: NonEmptyStr


class CurationBatch(FrozenModel):
    rows: tuple[RedactedJsonValue, ...]
    test_executions: Literal[0] = 0


def _training_split(raw: str) -> EvalResult[Literal["train", "val"]]:
    result = normalize_task_split(raw)
    if isinstance(result, Error):
        return Error(result.error)
    if result.ok == "test":
        return Error(
            SplitDataError(
                reason_code="holdout_quarantined",
                message=static_redacted_literal("Holdout rows are forbidden for curation"),
            )
        )
    return Ok(result.ok)


def _body(
    task_id: SafeTaskId, split: str, payload: PersistentMap[str, JsonValue]
) -> EvalResult[PersistentMap[str, JsonValue]]:
    try:
        _ = TypeAdapter(SafeTaskId).validate_python(task_id, strict=True)
    except ValidationError:
        return Error(
            SplitDataError(
                reason_code="invalid_curation_task_id",
                message=static_redacted_literal("Invalid curation task identifier"),
            )
        )
    if any(key in payload for key in ("split", "task_id", "provenance_header", "hmac_tag")):
        return Error(
            IsolationTamperError(
                reason_code="ambiguous_curation_record",
                message=static_redacted_literal("Record payload overrides supervisor metadata"),
            )
        )
    return Ok(payload.insert("task_id", task_id).insert("split", split))


def sign_curation_record(
    custody: HmacCustodyPort,
    key_id: HmacKeyId,
    *,
    task_id: SafeTaskId,
    split: str,
    payload: PersistentMap[str, JsonValue],
) -> EvalResult[CuratedRecord]:
    def sign(accepted: Literal["train", "val"]) -> EvalResult[CuratedRecord]:
        return (
            _body(task_id, accepted, payload)
            .bind(jcs_sha256)
            .bind(
                lambda digest: custody.sign_provenance(
                    key_id, task_id=task_id, split=accepted, payload_sha256=digest
                )
            )
            .map(
                lambda tag: CuratedRecord(
                    task_id=task_id,
                    split=accepted,
                    payload=payload,
                    provenance_header=tag.header_line,
                )
            )
        )

    return _training_split(split).bind(sign)


def verify_curation_record(
    custody: HmacCustodyPort, key_id: HmacKeyId, record: CuratedRecord, scrubber: SecretScrubberPort
) -> EvalResult[RedactedJsonValue]:
    def verify(body: PersistentMap[str, JsonValue]) -> EvalResult[RedactedJsonValue]:
        return (
            jcs_sha256(body)
            .bind(
                lambda digest: custody.verify_provenance(
                    key_id,
                    header_line=record.provenance_header,
                    task_id=record.task_id,
                    split=record.split,
                    payload_sha256=digest,
                    allow_test=False,
                )
            )
            .map(lambda _: scrubber.scrub_json(body))
        )

    return (
        _training_split(record.split)
        .bind(lambda split: _body(record.task_id, split, record.payload))
        .bind(verify)
    )


def curate_verified_records(
    custody: HmacCustodyPort,
    key_id: HmacKeyId,
    records: tuple[CuratedRecord, ...],
    scrubber: SecretScrubberPort,
) -> EvalResult[CurationBatch]:
    rows: list[RedactedJsonValue] = []
    for record in records:
        result = verify_curation_record(custody, key_id, record, scrubber)
        if isinstance(result, Error):
            return Error(result.error)
        rows.append(result.ok)
    return Ok(CurationBatch(rows=tuple(rows)))
