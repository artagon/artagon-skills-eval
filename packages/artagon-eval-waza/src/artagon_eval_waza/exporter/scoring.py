"""Deterministic offline scoring of redacted trace summaries (zero LLM or predict_fn calls)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Final

from expression import Error, Ok
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.plugins.contracts import OfflineScoringReceipt, OfflineScoringRequest
from artagon_eval_core.ports.effects import TrialTraceSummary
from artagon_eval_waza._errors import schema_error
from artagon_eval_waza.exporter.outcome import trial_waza_status

__all__ = ["WAZA_SCORERS", "score_traces"]

type TraceScorer = Callable[[TrialTraceSummary], float]


def _task_completion(trace: TrialTraceSummary) -> float:
    return 1.0 if trial_waza_status(trace) == "passed" else 0.0


def _error_free(trace: TrialTraceSummary) -> float:
    return 0.0 if trial_waza_status(trace) == "error" else 1.0


WAZA_SCORERS: Final[Mapping[str, TraceScorer]] = MappingProxyType(
    {
        "task_completion": _task_completion,
        "pass_rate": _task_completion,
        "error_free": _error_free,
    }
)


def _mean(scorer: TraceScorer, traces: tuple[TrialTraceSummary, ...]) -> float:
    if not traces:
        return 0.0
    return min(1.0, max(0.0, sum(scorer(trace) for trace in traces) / len(traces)))


def score_traces(request: OfflineScoringRequest) -> EvalResult[OfflineScoringReceipt]:
    """Mean per-scorer score over trace statuses; unknown scorer ids fail closed."""
    if any(scorer_id not in WAZA_SCORERS for scorer_id in request.scorer_ids):
        return Error(schema_error("unknown_waza_scorer"))
    means: HashTrieMap[str, float] = HashTrieMap(
        {
            scorer_id: _mean(WAZA_SCORERS[scorer_id], request.traces)
            for scorer_id in request.scorer_ids
        }
    )
    return Ok(
        OfflineScoringReceipt(
            sink_name="waza-outcome",
            scored_count=len(request.traces),
            predict_fn_used=False,
            mean_scores=means,
        )
    )
