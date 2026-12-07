"""Public custody effect contract."""

from __future__ import annotations

import hashlib
import hmac
from threading import Lock

from expression import Error, Ok

from artagon_eval_core.domain.errors import EvalResult, IsolationTamperError
from artagon_eval_core.domain.primitives import (
    CampaignId,
    HmacKeyId,
    TaskId,
    TaskSplit,
    static_redacted_literal,
)
from artagon_eval_core.ports.effects import (
    HmacCustodyPort,
    HoldoutLedgerUpdate,
    ProvenanceTag,
)

__all__ = ["HmacCustodyPort", "HoldoutLedgerUpdate", "ProvenanceTag"]


def _failure[T](reason: str) -> EvalResult[T]:
    return Error(
        IsolationTamperError(
            reason_code=reason, message=static_redacted_literal("Test port rejected operation")
        )
    )


class FakeHmacCustodyPort(HmacCustodyPort):
    def __init__(self) -> None:
        self._keys: dict[HmacKeyId, bytes] = {}
        self._counts: dict[tuple[str, str], int] = {}
        self._lock = Lock()

    def mint_campaign_key(self, campaign_id: CampaignId) -> EvalResult[HmacKeyId]:
        key_id = HmacKeyId(campaign_id)
        self._keys[key_id] = hashlib.sha256(b"test-fixture\0" + campaign_id.encode()).digest()
        return Ok(key_id)

    def sign_canonical_payload(self, key_id: HmacKeyId, canonical_bytes: bytes) -> EvalResult[str]:
        key = self._keys.get(key_id)
        return (
            Ok(hmac.digest(key, canonical_bytes, "sha256").hex())
            if key
            else _failure("unknown_key")
        )

    def verify_canonical_payload(
        self, key_id: HmacKeyId, canonical_bytes: bytes, expected_tag: str
    ) -> EvalResult[None]:
        return self.sign_canonical_payload(key_id, canonical_bytes).bind(
            lambda tag: (
                Ok(None)
                if hmac.compare_digest(tag.encode(), expected_tag.encode())
                else _failure("invalid_tag")
            )
        )

    def sign_provenance(
        self, key_id: HmacKeyId, *, task_id: TaskId, split: TaskSplit, payload_sha256: str
    ) -> EvalResult[ProvenanceTag]:
        body = f"ahe-provenance/v1\0{task_id}\0{split}\0{payload_sha256}".encode()
        return self.sign_canonical_payload(key_id, body).map(
            lambda tag: ProvenanceTag(
                task_id=task_id,
                split=split,
                payload_sha256=payload_sha256,
                hmac_tag=tag,
                header_line=f"[ahe_provenance task_id={task_id} split={split} tag={tag}]",
            )
        )

    def verify_provenance(
        self,
        key_id: HmacKeyId,
        *,
        header_line: str,
        task_id: TaskId,
        split: TaskSplit,
        payload_sha256: str,
        allow_test: bool = False,
    ) -> EvalResult[ProvenanceTag]:
        if split == "test" and not allow_test:
            return _failure("holdout_rejected")
        return self.sign_provenance(
            key_id, task_id=task_id, split=split, payload_sha256=payload_sha256
        ).bind(
            lambda expected: (
                Ok(expected)
                if hmac.compare_digest(expected.header_line.encode(), header_line.encode())
                else _failure("invalid_header")
            )
        )

    def increment_holdout_ledger(
        self,
        *,
        skill_id: str,
        test_digest: str,
        allow_holdout_reuse: bool,
        max_calls_before_reuse: int = 3,
    ) -> EvalResult[HoldoutLedgerUpdate]:
        with self._lock:
            pair = (skill_id, test_digest)
            count = self._counts.get(pair, 0)
            reset = count >= max_calls_before_reuse
            if reset and not allow_holdout_reuse:
                return _failure("holdout_limit")
            receipt = HoldoutLedgerUpdate(
                skill_id=skill_id,
                test_digest=test_digest,
                new_eval_count=1 if reset else count + 1,
                ledger_reset_by_operator=reset,
            )
            self._counts[pair] = receipt.new_eval_count
            return Ok(receipt)
