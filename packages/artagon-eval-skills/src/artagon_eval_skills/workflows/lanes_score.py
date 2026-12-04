"""Deterministically merge scores under a lock by (lane_id, task_id)."""

from __future__ import annotations

from pathlib import Path
from statistics import fmean

from expression import Error, Ok

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import SafeId, UnitFloat, static_redacted_literal
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_core.ports.effects import FilesystemPort
from artagon_eval_core.shell.custody_fs import tamper
from artagon_eval_skills.workflows.lanes_run import LaneResults
from artagon_eval_skills.workflows.support import confine_run, invalid, read_model, write_model


class LaneScore(FrozenModel):
    lane_id: SafeId
    task_id: SafeId
    score: UnitFloat


class LaneScores(FrozenModel):
    scores: tuple[LaneScore, ...] = ()


def merge_lane_scores(previous: LaneScores, incoming: LaneScores) -> EvalResult[LaneScores]:
    merged: dict[tuple[str, str], LaneScore] = {}
    for row in (*previous.scores, *incoming.scores):
        key = (row.lane_id, row.task_id)
        existing = merged.get(key)
        if existing is not None and existing.score != row.score:
            return invalid(
                "conflicting_lane_score",
                static_redacted_literal("Conflicting scores for the same lane and task"),
            )
        merged[key] = row
    return Ok(LaneScores(scores=tuple(merged[key] for key in sorted(merged))))


def read_scores(fs: FilesystemPort, path: Path) -> EvalResult[LaneScores]:
    try:
        _ = path.lstat()
    except FileNotFoundError:
        return Ok(LaneScores())
    except OSError:
        return Error(tamper("lane_scores_stat_failed"))
    return read_model(fs, path, LaneScores)


def _merge_file(fs: FilesystemPort, run: Path, incoming: LaneScores) -> EvalResult[LaneScores]:
    path = run / "lane-scores.json"
    with fs.exclusive_lock(run / ".lane-scores.lock") as locked:
        return (
            locked.bind(lambda _: read_scores(fs, path))
            .bind(lambda previous: merge_lane_scores(previous, incoming))
            .bind(lambda merged: write_model(fs, path, merged).map(lambda _: merged))
        )


def lanes_score(
    fs: FilesystemPort, repo_root: Path, run_dir: Path, incoming: LaneScores | None = None
) -> EvalResult[LaneScores]:
    return confine_run(fs, repo_root, run_dir).bind(
        lambda run: _select_scores(fs, run.path, incoming).bind(
            lambda scores: fs.create_private_dir_0700(run.path).bind(
                lambda _: _merge_file(fs, run.path, scores)
            )
        )
    )


def _select_scores(
    fs: FilesystemPort, path: Path, incoming: LaneScores | None
) -> EvalResult[LaneScores]:
    if incoming is not None:
        return Ok(incoming)
    return read_model(fs, path / "lane-results.json", LaneResults).bind(score_outputs)


def score_outputs(results: LaneResults) -> EvalResult[LaneScores]:
    rows = results.outputs
    if not rows or len({item.trial_id for item in rows}) != len(rows):
        return invalid("invalid_trial_results", static_redacted_literal("Invalid trial results"))
    scores: dict[tuple[str, str], list[float]] = {}
    for row in rows:
        scores.setdefault((row.lane_id, row.task_id), []).append(row.score)
    return Ok(
        LaneScores(
            scores=tuple(
                LaneScore(lane_id=lane, task_id=task, score=fmean(scores[(lane, task)]))
                for lane, task in sorted(scores)
            )
        )
    )
