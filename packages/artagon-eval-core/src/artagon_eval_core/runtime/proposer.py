"""Typed reflection boundary with body-bound provenance and zero holdout executions."""

from __future__ import annotations

from typing import Literal, Protocol

from expression import Error

from artagon_eval_core.domain.errors import EvalResult, SplitDataError
from artagon_eval_core.domain.primitives import HmacKeyId, NonEmptyStr, static_redacted_literal
from artagon_eval_core.domain.splits import QuarantinedSuiteSplit
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_core.ports.custody import HmacCustodyPort
from artagon_eval_core.ports.scrubber import SecretScrubberPort
from artagon_eval_core.runtime.curation import CuratedRecord, CurationBatch, curate_verified_records


class ProposalRequest(FrozenModel):
    instruction: NonEmptyStr
    reflection: CurationBatch


class ProposalResult(FrozenModel):
    candidate: NonEmptyStr
    test_executions: Literal[0] = 0


class ProposerPort(Protocol):
    def propose(self, request: ProposalRequest) -> EvalResult[ProposalResult]: ...


def verify_proposer_rows(
    custody: HmacCustodyPort,
    key_id: HmacKeyId,
    records: tuple[CuratedRecord, ...],
    suite: QuarantinedSuiteSplit,
    scrubber: SecretScrubberPort,
) -> EvalResult[CurationBatch]:
    allowed = {(case.task_id, "train") for case in suite.train_cases} | {
        (case.task_id, "val") for case in suite.val_cases
    }
    if any((record.task_id, record.split) not in allowed for record in records):
        return Error(
            SplitDataError(
                reason_code="proposer_row_outside_quarantine",
                message=static_redacted_literal("Reflection row outside quarantined suite"),
            )
        )
    return curate_verified_records(custody, key_id, records, scrubber)
