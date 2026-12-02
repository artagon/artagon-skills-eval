"""Pure trial outcome classifier, post-trial budget verdict, and closed promotion gate ADT."""

from __future__ import annotations

from typing import Annotated, Final, Literal

from expression import NOTHING, Error, Ok, Option, Some
from pydantic import Field

from artagon_eval_core.domain.errors import EvalResult, GateRejectedError, NormativeExitCode
from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.primitives import (
    ExecutionMode,
    NonNegFloat,
    NonNegInt,
    PositiveInt,
    Sha256Hex,
    SkillId,
    UnitFloat,
    static_redacted_literal,
)
from artagon_eval_core.domain.stats import CampaignVerdictKind, FiniteFloat, OpenUnitFloat
from artagon_eval_core.domain.trace_models import TraceWireStatus
from artagon_eval_core.domain.types import FrozenModel

RawRunnerState = Literal["completed", "failed", "timeout", "multiplexer_failed"]
GateRejectReason = Literal["lift_below_threshold", "not_significant"]
GateBlockReason = Literal[
    "inconclusive_quota_censored",
    "cassette_miss_threshold_exceeded",
    "confounded_billing_path",
    "candidate_equals_baseline",
    "insufficient_paired_units",
]

TIER2_EXECUTION_MODES: Final[frozenset[ExecutionMode]] = frozenset({"ntm", "cao", "herdr"})
_TEARDOWN_SIGNALS: Final[frozenset[int]] = frozenset({1, 15})  # POSIX SIGHUP and SIGTERM
_TEARDOWN_EXIT_CODES: Final[frozenset[int]] = frozenset({129, 143})  # 128 + signal
_UNEXECUTED: Final[frozenset[TraceWireStatus]] = frozenset(
    {"billing_violation", "isolation_failed"}
)
ESTIMATE_USD_PER_INPUT_TOKEN: Final[float] = 15.0e-6
ESTIMATE_USD_PER_OUTPUT_TOKEN: Final[float] = 75.0e-6


class ShimExit(FrozenModel):
    exit_code: NullableOption[int] = NOTHING
    signal: NullableOption[int] = NOTHING
    ended_mono_ns: NullableOption[NonNegInt] = NOTHING


class TeardownMarker(FrozenModel):
    teardown_started_mono_ns: NullableOption[NonNegInt] = NOTHING
    allow_legacy_unmonotonic: bool = False


class TrialRunObservation(FrozenModel):
    """Resolved runner and shim facts for one trial; raw stdout/stderr never enter the domain."""

    execution_mode: ExecutionMode
    raw_runner_state: RawRunnerState
    runner_exit_code: NullableOption[int] = NOTHING
    shim_receipt_present: bool = False
    shim_error_exit_code: NullableOption[int] = NOTHING  # present only when the shim itself failed
    shim_exit: NullableOption[ShimExit] = NOTHING
    teardown_marker: NullableOption[TeardownMarker] = NOTHING
    quota_censored: bool = False  # shell-resolved quota detector verdict
    cassette_miss_exceeded: bool = False


class OutcomeDecision(FrozenModel):
    status: TraceWireStatus  # one of the 8 trace wire statuses
    exit_code: NullableOption[int] = NOTHING
    ignore_shim_exit: bool = False


class TrialUsage(FrozenModel):
    input_tokens: NullableOption[NonNegInt] = NOTHING
    output_tokens: NullableOption[NonNegInt] = NOTHING
    reasoning_tokens: NullableOption[NonNegInt] = NOTHING
    usage_complete: bool = False
    cost_usd: NullableOption[NonNegFloat] = NOTHING
    cost_complete: bool = False


class PostTrialBudgetVerdict(FrozenModel):
    """Fail-closed post-trial token and cost budget evaluation result."""

    budget_exceeded: bool
    upgraded_status: NullableOption[TraceWireStatus] = NOTHING
    total_tokens: NonNegInt
    estimated_cost_usd: NonNegFloat


class _GateSubject(FrozenModel):
    skill_id: SkillId
    candidate_sha256: Sha256Hex
    baseline_sha256: Sha256Hex


class PromotionEvidence(_GateSubject):
    lift: FiniteFloat
    p_value: UnitFloat
    paired_units: NonNegInt
    campaign_verdict: CampaignVerdictKind = "completed"
    confounded_billing_path: bool = False


class GateAccepted(_GateSubject):
    kind: Literal["accepted"] = "accepted"  # proof token: the only verdict a patch is built from
    lift: FiniteFloat
    p_value: UnitFloat


class GateRejected(FrozenModel):
    kind: Literal["rejected"] = "rejected"  # admissible evidence, too weak to promote
    reason_code: GateRejectReason
    evidence: PromotionEvidence


class GateBlocked(FrozenModel):
    kind: Literal["blocked"] = "blocked"  # inadmissible evidence: the comparison is untrusted
    reason_code: GateBlockReason
    evidence: PromotionEvidence


GateVerdict = Annotated[GateAccepted | GateRejected | GateBlocked, Field(discriminator="kind")]


class PromotionGatePolicy(FrozenModel):
    alpha: OpenUnitFloat = 0.05
    min_lift: FiniteFloat = 0.0
    min_paired_units: PositiveInt = 1


DEFAULT_PROMOTION_GATE_POLICY: Final[PromotionGatePolicy] = PromotionGatePolicy()


def _is_post_completion_teardown(shim: ShimExit, marker: TeardownMarker) -> bool:
    by_signal = shim.signal.map(lambda sig: sig in _TEARDOWN_SIGNALS).default_value(False)
    by_code = shim.exit_code.map(lambda rc: rc in _TEARDOWN_EXIT_CODES).default_value(False)
    ended, started = shim.ended_mono_ns, marker.teardown_started_mono_ns
    legacy = ended.is_none() and started.is_none() and marker.allow_legacy_unmonotonic
    ordered = ended.map2(lambda end, start: end >= start, started).default_value(False)
    return (by_signal or by_code) and (legacy or ordered)


def should_ignore_teardown_exit(obs: TrialRunObservation) -> bool:
    """True when a Tier-2 pane teardown SIGTERM/SIGHUP occurred after idle completion."""
    if obs.execution_mode not in TIER2_EXECUTION_MODES or obs.raw_runner_state != "completed":
        return False
    marked = obs.shim_exit.map2(_is_post_completion_teardown, obs.teardown_marker)
    return marked.default_value(False)


def resolve_effective_exit_code(obs: TrialRunObservation, *, ignore_shim_exit: bool) -> Option[int]:
    """Effective subject exit code across headless and Tier-2 multiplexer runners."""
    shim_code = obs.shim_exit.bind(lambda shim: shim.exit_code)
    if not ignore_shim_exit and obs.raw_runner_state != "timeout" and shim_code.is_some():
        return shim_code
    unreported = obs.runner_exit_code.is_none() or ignore_shim_exit
    if obs.execution_mode in TIER2_EXECUTION_MODES and unreported:
        if obs.raw_runner_state == "completed":
            return Some(0)
        return obs.runner_exit_code.or_else(Some(1))
    return obs.runner_exit_code


def _shim_error_status(error_exit_code: int) -> TraceWireStatus:
    if error_exit_code == NormativeExitCode.BILLING_GUARD:
        return "billing_violation"
    return "isolation_failed" if error_exit_code == NormativeExitCode.ISOLATION_TAMPER else "failed"


def _missing_receipt_status(obs: TrialRunObservation) -> TraceWireStatus:
    if obs.raw_runner_state == "completed":
        return "isolation_failed"
    headless_failure = obs.execution_mode == "headless" and obs.raw_runner_state == "failed"
    return "failed" if headless_failure else "multiplexer_failed"


def _status_without_shim_error(obs: TrialRunObservation, exit_code: Option[int]) -> TraceWireStatus:
    if obs.raw_runner_state == "timeout":
        return "timeout"
    if obs.quota_censored:
        return "quota_censored"
    if not obs.shim_receipt_present:
        return _missing_receipt_status(obs)
    if obs.cassette_miss_exceeded:
        return "cassette_miss_failed"
    clean_exit = exit_code.map(lambda rc: rc == 0).default_value(False)
    return "completed" if clean_exit and obs.raw_runner_state == "completed" else "failed"


def classify_trial_outcome(obs: TrialRunObservation) -> OutcomeDecision:
    """Classify by precedence: shim error, timeout, quota, missing receipt, cassette miss, exit."""
    ignore = should_ignore_teardown_exit(obs)
    effective = resolve_effective_exit_code(obs, ignore_shim_exit=ignore)
    match obs.shim_error_exit_code:
        case Some(code):
            status = _shim_error_status(code)
        case _:
            status = _status_without_shim_error(obs, effective)
    exit_code = obs.shim_error_exit_code.or_else(effective)
    return OutcomeDecision(status=status, exit_code=exit_code, ignore_shim_exit=ignore)


def _complete_tokens(usage: TrialUsage) -> bool:
    return usage.usage_complete and usage.input_tokens.is_some() and usage.output_tokens.is_some()


def _was_executed(usage: TrialUsage, status: TraceWireStatus, *, observed: bool) -> bool:
    return status not in _UNEXECUTED and (observed or usage.cost_usd.is_some())


def _cost_cap_exceeded(
    cap: float, usage: TrialUsage, *, complete_tokens: bool, estimate: float, executed: bool
) -> bool:
    match usage.cost_usd:
        case Some(cost) if cost > cap:
            return True
        case Some(cost):
            partial = (cost + estimate > cap) if complete_tokens else executed
            return (not usage.cost_complete) and partial
        case _:
            return (estimate > cap) if complete_tokens else executed


def evaluate_post_trial_budget(
    usage: TrialUsage,
    *,
    status: TraceWireStatus,
    shim_receipt_present: bool,
    layers_present: bool = False,
    max_tokens: Option[int] = NOTHING,
    max_cost_usd: Option[float] = NOTHING,
) -> PostTrialBudgetVerdict:
    """Fail-closed cap check: an executed trial with incomplete telemetry exceeds a set cap."""
    complete_tokens = _complete_tokens(usage)
    in_tok = usage.input_tokens.default_value(0)
    out_tok = usage.output_tokens.default_value(0) + usage.reasoning_tokens.default_value(0)
    total = in_tok + out_tok
    estimate = in_tok * ESTIMATE_USD_PER_INPUT_TOKEN + out_tok * ESTIMATE_USD_PER_OUTPUT_TOKEN
    observed = shim_receipt_present or layers_present
    executed = _was_executed(usage, status, observed=observed or total > 0)
    blind_spend = executed and not complete_tokens
    tokens_exceeded = max_tokens.map(lambda cap: blind_spend or total > cap).default_value(False)
    cost_exceeded = max_cost_usd.map(
        lambda cap: _cost_cap_exceeded(
            cap, usage, complete_tokens=complete_tokens, estimate=estimate, executed=executed
        )
    ).default_value(False)
    exceeded = tokens_exceeded or cost_exceeded
    upgrade = exceeded and status not in _UNEXECUTED
    return PostTrialBudgetVerdict(
        budget_exceeded=exceeded,
        upgraded_status=Some("billing_violation") if upgrade else NOTHING,
        total_tokens=total,
        estimated_cost_usd=estimate,
    )


def evaluate_promotion_gate(
    evidence: PromotionEvidence, policy: PromotionGatePolicy = DEFAULT_PROMOTION_GATE_POLICY
) -> GateVerdict:
    """Closed promotion decision: inadmissible evidence blocks, weak evidence rejects."""
    campaign = evidence.campaign_verdict
    blocks: tuple[tuple[bool, GateBlockReason], ...] = (
        (campaign == "inconclusive_quota_censored", "inconclusive_quota_censored"),
        (campaign == "cassette_miss_threshold_exceeded", "cassette_miss_threshold_exceeded"),
        (evidence.confounded_billing_path, "confounded_billing_path"),
        (evidence.candidate_sha256 == evidence.baseline_sha256, "candidate_equals_baseline"),
        (evidence.paired_units < policy.min_paired_units, "insufficient_paired_units"),
    )
    rejects: tuple[tuple[bool, GateRejectReason], ...] = (
        (evidence.lift <= policy.min_lift, "lift_below_threshold"),
        (evidence.p_value > policy.alpha, "not_significant"),
    )
    blocked: tuple[GateBlockReason, ...] = tuple(reason for hit, reason in blocks if hit)
    rejected: tuple[GateRejectReason, ...] = tuple(reason for hit, reason in rejects if hit)
    if blocked:
        return GateBlocked(reason_code=blocked[0], evidence=evidence)
    if rejected:
        return GateRejected(reason_code=rejected[0], evidence=evidence)
    return GateAccepted(
        skill_id=evidence.skill_id,
        candidate_sha256=evidence.candidate_sha256,
        baseline_sha256=evidence.baseline_sha256,
        lift=evidence.lift,
        p_value=evidence.p_value,
    )


def gate_verdict_to_result(verdict: GateVerdict) -> EvalResult[GateAccepted]:
    """`Ok(GateAccepted)`, or `Error(GateRejectedError)` (exit 1) for a rejected or blocked gate."""
    if isinstance(verdict, GateAccepted):
        return Ok(verdict)
    message = static_redacted_literal("Promotion gate did not accept the candidate")
    return Error(GateRejectedError(reason_code=verdict.reason_code, message=message))
