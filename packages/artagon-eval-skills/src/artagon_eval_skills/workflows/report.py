"""Render deterministic campaign summaries from numeric scores and gate outcomes."""

from __future__ import annotations

from typing import Literal

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.outcome import GateAccepted
from artagon_eval_core.domain.primitives import NonNegInt, RedactedStr, UnitFloat
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_core.ports.effects import SecretScrubberPort
from artagon_eval_skills.workflows.gate_receipt import GateRecord
from artagon_eval_skills.workflows.lanes_score import LaneScores, merge_lane_scores


class ReportScore(FrozenModel):
    lane_id: RedactedStr
    task_id: RedactedStr
    score: float


class CampaignReport(FrozenModel):
    scores: tuple[ReportScore, ...]
    gate: Literal["accepted", "rejected", "blocked", "unavailable"]
    holdout_count: NonNegInt
    paired_lift: float | None
    p_value: UnitFloat | None
    markdown: RedactedStr


def _markdown_cell(value: RedactedStr) -> str:
    return value.replace("\\", "\\\\").replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def _gate_statistics(record: GateRecord | None) -> tuple[float | None, float | None]:
    if record is None:
        return None, None
    outcome = record.verdict
    evidence = outcome if isinstance(outcome, GateAccepted) else outcome.evidence
    return evidence.lift, evidence.p_value


def _render_report(
    results: LaneScores, gate: GateRecord | None, scrubber: SecretScrubberPort
) -> CampaignReport:
    verdict = "unavailable" if gate is None else gate.verdict.kind
    holdout_count = 0 if gate is None else gate.holdout_count
    rows = tuple(
        ReportScore(
            lane_id=scrubber.scrub(row.lane_id),
            task_id=scrubber.scrub(row.task_id),
            score=row.score,
        )
        for row in results.scores
    )
    header = f"# Skill evaluation\n\nGate {verdict}. Holdout uses {holdout_count}.\n\n"
    lift, p_value = _gate_statistics(gate)
    if lift is not None and p_value is not None:
        header += f"Paired lift {lift:.6f}. P-value {p_value:.6f}.\n\n"
    table = "| Lane | Task | Score |\n| --- | --- | --- |\n" + "".join(
        f"| {_markdown_cell(row.lane_id)} | {_markdown_cell(row.task_id)} | {row.score:.6f} |\n"
        for row in rows
    )
    return CampaignReport(
        scores=rows,
        gate=verdict,
        holdout_count=holdout_count,
        paired_lift=lift,
        p_value=p_value,
        markdown=scrubber.scrub(header + table),
    )


def report(
    results: LaneScores, gate: GateRecord | None, scrubber: SecretScrubberPort
) -> EvalResult[CampaignReport]:
    return merge_lane_scores(LaneScores(), results).map(
        lambda ordered: _render_report(ordered, gate, scrubber)
    )
