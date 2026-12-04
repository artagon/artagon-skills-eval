"""Bridge a trusted holdout runner command into paired evaluation."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from time import monotonic

from expression import Error, Some

from artagon_eval_core.domain.errors import EvalResult, MultiplexerError
from artagon_eval_core.domain.primitives import static_redacted_literal
from artagon_eval_core.domain.types import PersistentMap
from artagon_eval_core.ports.effects import (
    SecretScrubberPort,
    SubprocessPort,
    SubprocessRequest,
    SubprocessResult,
)
from artagon_eval_core.runtime.latch import CampaignAbortLatch, LaunchBudget
from artagon_eval_skills.workflows.gate import HoldoutTrial, PairedScores
from artagon_eval_skills.workflows.lanes_run import checked_output
from artagon_eval_skills.workflows.support import decode_model


@dataclass(frozen=True, slots=True)
class PairedSubprocessEvaluator:
    runner: SubprocessPort
    scrubber: SecretScrubberPort
    argv: tuple[str, ...]
    cwd: Path
    env: PersistentMap[str, str]
    deadline: float
    latch: CampaignAbortLatch
    budget: LaunchBudget

    def _request(self, trial: HoldoutTrial) -> EvalResult[SubprocessResult]:
        remaining = self.deadline - monotonic()
        if remaining <= 0.0:
            return Error(
                MultiplexerError(
                    reason_code="holdout_deadline_exceeded",
                    message=static_redacted_literal("Holdout evaluation ran out of wall time"),
                )
            )
        return self.runner.run(
            SubprocessRequest(
                argv=self.argv,
                cwd=self.cwd,
                env=self.env,
                timeout_seconds=remaining,
                stdin_text=Some(trial.model_dump_json()),
            )
        )

    def _scores(self, response: SubprocessResult) -> EvalResult[PairedScores]:
        return checked_output(response, self.scrubber).bind(
            lambda _: decode_model(PairedScores, response.stdout)
        )

    def __call__(self, trial: HoldoutTrial, /) -> EvalResult[PairedScores]:
        result = (
            self.latch.check()
            .bind(lambda _: self.budget.consume())
            .bind(lambda _: self._request(trial))
            .bind(self._scores)
        )
        if isinstance(result, Error):
            self.latch.trip(result.error)
        return result
