"""Vendor-blind judge panel runner returning `EvalResult[JudgePanelVerdict]`.

Order is fail-closed: the vendor-blind check runs first, then the prompt is built and passes
the leak canary, and only then is any judge process started. A judge receives the prompt on
stdin, so prompt text never appears in an argv or a process listing.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

from expression import NOTHING, Error, Ok, Some
from pydantic import Field
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.judge_policy import MIN_JUDGE_PANEL_SIZE, assert_vendor_blind_judge
from artagon_eval_core.domain.primitives import (
    NonEmptyStr,
    NonNegFloat,
    NonNegInt,
    PositiveInt,
    Sha256Hex,
    UnitFloat,
    VendorFamily,
)
from artagon_eval_core.domain.types import FrozenModel, PersistentMap
from artagon_eval_core.ports.effects import (
    SecretScrubberPort,
    SubprocessPort,
    SubprocessRequest,
    SubprocessResult,
)
from artagon_eval_core.shell.judge_blind import (
    BlindPrompt,
    JudgeRequest,
    build_blind_prompt,
    judge_error,
    parse_judge_scores,
)

__all__ = [
    "JudgeMemberVerdict",
    "JudgePanelVerdict",
    "JudgeSeat",
    "run_judge_panel",
]

_DEFAULT_TIMEOUT_SECONDS: Final[float] = 300.0


def _empty_scores() -> HashTrieMap[str, float]:
    return HashTrieMap()


@dataclass(frozen=True, slots=True)
class JudgeSeat:
    """One panel member: its vendor family and the resolved argv that reads the prompt on stdin."""

    judge_id: str
    vendor_family: VendorFamily
    argv: tuple[str, ...]
    env: HashTrieMap[str, str] = HashTrieMap()  # noqa: RUF009 - immutable persistent map
    timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS


class JudgeMemberVerdict(FrozenModel):
    """One judge outcome; `scores` is keyed by real candidate id and is empty on failure."""

    judge_id: NonEmptyStr
    vendor_family: VendorFamily
    status: Literal["scored", "failed"]
    reason_code: NullableOption[NonEmptyStr] = NOTHING
    scores: PersistentMap[str, UnitFloat] = Field(default_factory=_empty_scores)
    duration_ms: NonNegFloat = 0.0


class JudgePanelVerdict(FrozenModel):
    """Median panel score per candidate plus the proof flags for blindness and the canary."""

    schema_version: Literal["harness-eval-judge-verdict/v1"] = "harness-eval-judge-verdict/v1"
    panel_size: PositiveInt
    scored_judges: NonNegInt
    vendor_blind: Literal[True] = True
    canary_verified: Literal[True] = True
    prompt_sha256: Sha256Hex
    scores: PersistentMap[str, UnitFloat]
    members: tuple[JudgeMemberVerdict, ...]


def _failed(seat: JudgeSeat, reason_code: str, duration_ms: float = 0.0) -> JudgeMemberVerdict:
    return JudgeMemberVerdict(
        judge_id=seat.judge_id,
        vendor_family=seat.vendor_family,
        status="failed",
        reason_code=Some(reason_code),
        duration_ms=duration_ms,
    )


def _score_member(
    seat: JudgeSeat, result: SubprocessResult, prompt: BlindPrompt
) -> JudgeMemberVerdict:
    if result.timed_out:
        return _failed(seat, "judge_timeout", result.duration_ms)
    if result.returncode != 0:
        return _failed(seat, "judge_process_failed", result.duration_ms)
    parsed = parse_judge_scores(result.stdout, tuple(sorted(prompt.codes)))
    if isinstance(parsed, Error):
        return _failed(seat, parsed.error.reason_code, result.duration_ms)
    by_candidate = HashTrieMap({prompt.codes[code]: score for code, score in parsed.ok.items()})
    return JudgeMemberVerdict(
        judge_id=seat.judge_id,
        vendor_family=seat.vendor_family,
        status="scored",
        scores=by_candidate,
        duration_ms=result.duration_ms,
    )


def _run_member(
    seat: JudgeSeat, prompt: BlindPrompt, runner: SubprocessPort, cwd: Path
) -> JudgeMemberVerdict:
    if not seat.argv or seat.timeout_seconds <= 0:
        return _failed(seat, "judge_invalid_seat")
    request = SubprocessRequest(
        argv=seat.argv,
        cwd=cwd,
        env=seat.env,
        timeout_seconds=seat.timeout_seconds,
        stdin_text=Some(str(prompt.text)),
    )
    ran = runner.run(request)
    if isinstance(ran, Error):
        return _failed(seat, "judge_process_failed")
    return _score_member(seat, ran.ok, prompt)


def _aggregate(
    members: tuple[JudgeMemberVerdict, ...], prompt: BlindPrompt, min_scored: int
) -> EvalResult[JudgePanelVerdict]:
    scored = tuple(member for member in members if member.status == "scored")
    if len(scored) < min_scored:
        return Error(judge_error("judge_quorum_not_met"))
    candidates = tuple(sorted(prompt.codes.values()))
    medians = {
        candidate: float(statistics.median(member.scores[candidate] for member in scored))
        for candidate in candidates
    }
    return Ok(
        JudgePanelVerdict(
            panel_size=len(members),
            scored_judges=len(scored),
            prompt_sha256=prompt.sha256,
            scores=HashTrieMap(medians),
            members=members,
        )
    )


def run_judge_panel(
    request: JudgeRequest,
    seats: tuple[JudgeSeat, ...],
    *,
    runner: SubprocessPort,
    scrubber: SecretScrubberPort,
    cwd: Path,
    secret_canaries: tuple[str, ...] = (),
    min_scored: int = MIN_JUDGE_PANEL_SIZE,
) -> EvalResult[JudgePanelVerdict]:
    """Blind, canary-check, run every judge, and aggregate by median; no judge sees a real id."""
    subjects: tuple[VendorFamily, ...] = tuple(
        sorted(frozenset(candidate.vendor_family for candidate in request.candidates))
    )
    blind = assert_vendor_blind_judge(
        judge_families=tuple(seat.vendor_family for seat in seats), subject_families=subjects
    )
    if isinstance(blind, Error):
        return Error(blind.error)
    if len({seat.judge_id for seat in seats}) != len(seats):
        return Error(judge_error("judge_duplicate_seat"))
    built = build_blind_prompt(request, scrubber, secret_canaries=secret_canaries)
    if isinstance(built, Error):
        return Error(built.error)
    prompt = built.ok
    members = tuple(_run_member(seat, prompt, runner, cwd) for seat in seats)
    return _aggregate(members, prompt, max(1, min_scored))
