"""Export only authenticated, scrubbed training and validation dataset rows."""

from __future__ import annotations

from typing import Literal, Protocol

from expression import Error
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import (
    ConfinedScratchPath,
    HmacKeyId,
    NonNegInt,
    RedactedStr,
)
from artagon_eval_core.domain.types import FrozenModel, JsonValue
from artagon_eval_core.plugins.contracts import AdapterRuntimeDeps
from artagon_eval_core.runtime.curation import CuratedRecord, CurationBatch, curate_verified_records
from artagon_eval_core.runtime.jcs import jcs_bytes
from artagon_eval_observability._export import missing_destination

__all__ = ["CuratedDatasetReceipt", "DatasetUpload", "export_curated_dataset"]


class DatasetUpload(Protocol):
    def __call__(self, batch: CurationBatch, /) -> EvalResult[RedactedStr]: ...


class CuratedDatasetReceipt(FrozenModel):
    exported_row_count: NonNegInt
    test_executions: Literal[0] = 0
    destination: RedactedStr


def _write_batch(
    batch: CurationBatch, root: ConfinedScratchPath, deps: AdapterRuntimeDeps
) -> EvalResult[RedactedStr]:
    path = root.child_rel("curated-dataset.json")
    payload: HashTrieMap[str, JsonValue] = HashTrieMap(
        {"rows": batch.rows, "test_executions": batch.test_executions}
    )
    return (
        jcs_bytes(payload)
        .bind(lambda body: deps.fs.atomic_write_0600(path, body))
        .map(lambda _: deps.scrubber.scrub(str(path)))
    )


def export_curated_dataset(
    records: tuple[CuratedRecord, ...],
    deps: AdapterRuntimeDeps,
    *,
    key_id: HmacKeyId,
    out_path: ConfinedScratchPath | None = None,
    upload: DatasetUpload | None = None,
) -> EvalResult[CuratedDatasetReceipt]:
    """Verify the entire batch before passing it to exactly one destination."""
    if (out_path is None) == (upload is None):
        return Error(missing_destination())
    curated = curate_verified_records(deps.custody, key_id, records, deps.scrubber)
    if isinstance(curated, Error):
        return Error(curated.error)
    batch = curated.ok
    if out_path is not None:
        written = _write_batch(batch, out_path, deps)
    elif upload is not None:
        written = upload(batch)
    else:
        return Error(missing_destination())
    return written.map(
        lambda destination: CuratedDatasetReceipt(
            exported_row_count=len(batch.rows), destination=deps.scrubber.scrub(destination)
        )
    )
