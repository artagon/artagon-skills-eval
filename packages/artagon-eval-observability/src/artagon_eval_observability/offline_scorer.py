"""Deterministic scoring of already-redacted trial summaries."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from types import MappingProxyType

from expression import Error, Ok, Some
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult, SchemaUsageError
from artagon_eval_core.domain.primitives import static_redacted_literal
from artagon_eval_core.domain.types import JsonValue
from artagon_eval_core.plugins.contracts import (
    AdapterRuntimeDeps,
    OfflineScoringReceipt,
    OfflineScoringRequest,
)
from artagon_eval_core.ports.effects import TrialTraceSummary
from artagon_eval_core.runtime.jcs import jcs_bytes

type Scorer = Callable[[TrialTraceSummary], float]


def _error(reason: str) -> SchemaUsageError:
    return SchemaUsageError(
        reason_code=reason, message=static_redacted_literal("Invalid offline scoring request")
    )


def _non_empty(trace: TrialTraceSummary) -> float:
    output = trace.final_output_text
    return float(isinstance(output, Some) and bool(output.value.strip()))


_BUILTINS: Mapping[str, Scorer] = MappingProxyType(
    {
        "completion_rate": lambda trace: float(trace.status == "completed"),
        "non_empty_output": _non_empty,
        "redaction_verified": lambda trace: float(trace.redaction_applied),
        "no_billing_violation": lambda trace: float(trace.status != "billing_violation"),
        "no_isolation_failure": lambda trace: float(trace.status != "isolation_failed"),
    }
)


def latency_slo(max_duration_ms: float) -> EvalResult[Scorer]:
    """Create a latency scorer using an explicit, finite, nonnegative threshold."""
    if not math.isfinite(max_duration_ms) or max_duration_ms < 0:
        return Error(_error("invalid_latency_slo"))
    return Ok(lambda trace: float(trace.duration_ms <= max_duration_ms))


def _trace_json(trace: TrialTraceSummary) -> JsonValue:
    output = trace.final_output_text
    return HashTrieMap(
        {
            "schema_version": trace.schema_version,
            "trial_id": trace.trial_id,
            "campaign_id": trace.campaign_id,
            "arm_id": trace.arm_id,
            "task_id": trace.task_id,
            "harness": trace.harness,
            "status": trace.status,
            "final_output_text": str(output.value) if isinstance(output, Some) else None,
            "redaction_applied": trace.redaction_applied,
            "duration_ms": trace.duration_ms,
        }
    )


def _valid_values(values: tuple[float, ...]) -> bool:
    return all(
        type(value) is float and math.isfinite(value) and 0 <= value <= 1 for value in values
    )


def _score_values(
    request: OfflineScoringRequest, extensions: Mapping[str, Scorer]
) -> EvalResult[tuple[tuple[float, ...], ...]]:
    if not request.traces:
        return Error(_error("empty_traces"))
    if len(set(request.scorer_ids)) != len(request.scorer_ids):
        return Error(_error("duplicate_scorer"))
    rows: list[tuple[float, ...]] = []
    for scorer_id in request.scorer_ids:
        scorer = _BUILTINS.get(scorer_id) or extensions.get(scorer_id)
        if scorer is None:
            return Error(_error("unknown_scorer"))
        try:
            values = tuple(scorer(trace) for trace in request.traces)
        except (RuntimeError, ValueError, TypeError):
            return Error(_error("scorer_failed"))
        if not _valid_values(values):
            return Error(_error("invalid_scorer_value"))
        rows.append(values)
    return Ok(tuple(rows))


def score_offline(
    request: OfflineScoringRequest,
    deps: AdapterRuntimeDeps,
    *,
    extensions: Mapping[str, Scorer] = MappingProxyType({}),
) -> EvalResult[OfflineScoringReceipt]:
    """Score summaries and require custody to sign their canonical evidence."""
    scores = _score_values(request, extensions)
    if isinstance(scores, Error):
        return scores
    rows = scores.ok
    means = HashTrieMap(
        {
            scorer_id: math.fsum(values) / len(values)
            for scorer_id, values in zip(request.scorer_ids, rows, strict=True)
        }
    )
    payload: JsonValue = HashTrieMap(
        {
            "sink_name": request.sink_name,
            "traces": tuple(_trace_json(trace) for trace in request.traces),
            "scorers": tuple(
                HashTrieMap({"id": scorer_id, "values": values, "mean": means[scorer_id]})
                for scorer_id, values in zip(request.scorer_ids, rows, strict=True)
            ),
        }
    )
    encoded = jcs_bytes(payload)
    if isinstance(encoded, Error):
        return encoded
    signed = deps.custody.sign_canonical_payload(request.hmac_key_id, encoded.ok)
    if isinstance(signed, Error):
        return signed
    return Ok(
        OfflineScoringReceipt(
            sink_name=request.sink_name, scored_count=len(request.traces), mean_scores=means
        )
    )
