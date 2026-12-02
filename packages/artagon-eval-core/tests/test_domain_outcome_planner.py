"""Property and example tests for outcome, gate, judge policy, assertions, traces, and planner."""

from __future__ import annotations

import ast
import importlib.resources
import itertools
import re
import string
from typing import assert_never

import pytest
import yaml
from expression import NOTHING, Error, Ok, Option, Result, Some
from hypothesis import given, strategies as st
from pydantic import TypeAdapter, ValidationError
from rpds import HashTrieMap

from artagon_eval_core.domain import (
    assertions as asr,
    judge_policy as jp,
    planner as pl,
    trace_models as tm,
)
from artagon_eval_core.domain.auth import (
    ApiKeyAuth,
    CassetteReplayMcpServer,
    FiniteBudget,
    HttpMcpServer,
    McpServerSpec,
    StdioMcpServer,
    SubscriptionAuth,
)
from artagon_eval_core.domain.billing import METERED_BILLING_ENV_VARS, detect_metered_billing_env
from artagon_eval_core.domain.capability import (
    AuthCapability,
    HarnessCapability,
    HeadlessInvocationSpec,
    OtelCapability,
    SystemPromptCapability,
    SystemPromptModeRule,
    TranscriptCapability,
)
from artagon_eval_core.domain.errors import (
    BillingGuardError,
    EvalError,
    GateRejectedError,
    IsolationTamperError,
    NormativeExitCode,
    SchemaUsageError,
)
from artagon_eval_core.domain.outcome import (
    TIER2_EXECUTION_MODES,
    GateAccepted,
    GateBlocked,
    GateRejected,
    GateVerdict,
    PromotionEvidence,
    PromotionGatePolicy,
    ShimExit,
    TeardownMarker,
    TrialRunObservation,
    TrialUsage,
    classify_trial_outcome,
    evaluate_post_trial_budget,
    evaluate_promotion_gate,
    gate_verdict_to_result,
)
from artagon_eval_core.domain.primitives import (
    ArmId,
    CampaignId,
    RedactedStr,
    TaskId,
    TrialId,
    VendorFamily,
    _mint_redacted_str,
)

_SHA_A, _SHA_B = "a" * 64, "b" * 64
_STATUSES: tuple[tm.TraceWireStatus, ...] = (
    "completed",
    "failed",
    "timeout",
    "quota_censored",
    "billing_violation",
    "isolation_failed",
    "multiplexer_failed",
    "cassette_miss_failed",
)
_HARNESS_NAMES = ("agy", "claude", "codex", "copilot", "grok")
_NEUTRAL_WORDS = ("alpha", "result", "passes", "42", "ok", "diff", "summary")
_FAMILIES: tuple[VendorFamily, ...] = ("anthropic", "openai", "google", "xai", "mistral")
_PURE_MODULES = (
    "stats",
    "stats_inference",
    "pareto",
    "pareto_policies",
    "pareto_frontier",
    "outcome",
    "judge_policy",
    "trace_models",
    "assertions",
    "planner",
    "planner_models",
    "planner_env",
)
_IMPURE_IMPORTS = frozenset(
    {
        "os",
        "sys",
        "io",
        "pathlib",
        "tempfile",
        "glob",
        "subprocess",
        "shutil",
        "socket",
        "urllib",
        "fcntl",
        "typer",
        "click",
        "duckdb",
        "pyarrow",
        "pluggy",
    }
)


def _ok[T](res: Result[T, EvalError]) -> T:
    match res:
        case Ok(value):
            return value
        case _:
            pytest.fail(f"expected Ok result, got {res!r}")


def _err(res: Result[object, EvalError]) -> EvalError:
    match res:
        case Error(err):
            return err
        case _:
            pytest.fail("expected Error result")


def _opt[T](strategy: st.SearchStrategy[T]) -> st.SearchStrategy[Option[T]]:
    return st.one_of(st.just(NOTHING), strategy.map(Some))


def _red(text: str) -> RedactedStr:
    return _mint_redacted_str(text)


# ------------------------------------------------------------------ outcome classifier

_observations = st.builds(
    TrialRunObservation,
    execution_mode=st.sampled_from(("headless", "ntm", "herdr", "cao")),
    raw_runner_state=st.sampled_from(("completed", "failed", "timeout", "multiplexer_failed")),
    runner_exit_code=_opt(st.sampled_from((0, 1, 143))),
    shim_receipt_present=st.booleans(),
    shim_error_exit_code=_opt(st.sampled_from((2, 4, 5, 7))),
    shim_exit=_opt(
        st.builds(
            ShimExit,
            exit_code=_opt(st.sampled_from((0, 1, 129, 143))),
            signal=_opt(st.sampled_from((1, 9, 15))),
            ended_mono_ns=_opt(st.integers(min_value=0, max_value=50)),
        )
    ),
    teardown_marker=_opt(
        st.builds(
            TeardownMarker,
            teardown_started_mono_ns=_opt(st.integers(min_value=0, max_value=50)),
            allow_legacy_unmonotonic=st.booleans(),
        )
    ),
    quota_censored=st.booleans(),
    cassette_miss_exceeded=st.booleans(),
)


@pytest.mark.property
@given(obs=_observations)
def test_trial_outcome_is_total_and_follows_precedence(obs: TrialRunObservation) -> None:
    decision = classify_trial_outcome(obs)
    assert decision == classify_trial_outcome(obs)
    assert decision.status in _STATUSES
    if decision.ignore_shim_exit:
        assert obs.execution_mode in TIER2_EXECUTION_MODES
        assert obs.raw_runner_state == "completed"
    match obs.shim_error_exit_code:
        case Some(code):
            expected = {4: "billing_violation", 5: "isolation_failed"}.get(code, "failed")
            assert decision.status == expected
            assert decision.exit_code == Some(code)
        case _:
            if obs.raw_runner_state == "timeout":
                assert decision.status == "timeout"
            elif obs.quota_censored:
                assert decision.status == "quota_censored"
    if decision.status == "completed":
        assert obs.raw_runner_state == "completed"
        assert obs.shim_receipt_present
        assert not obs.quota_censored
        assert not obs.cassette_miss_exceeded
        assert obs.shim_error_exit_code == NOTHING
        assert decision.exit_code == Some(0)


def test_trial_outcome_examples() -> None:
    clean = TrialRunObservation(
        execution_mode="headless",
        raw_runner_state="completed",
        runner_exit_code=Some(0),
        shim_receipt_present=True,
    )
    assert classify_trial_outcome(clean).status == "completed"
    no_receipt = TrialRunObservation(
        execution_mode="headless", raw_runner_state="completed", runner_exit_code=Some(0)
    )
    assert classify_trial_outcome(no_receipt).status == "isolation_failed"
    pane_lost = TrialRunObservation(execution_mode="ntm", raw_runner_state="failed")
    assert classify_trial_outcome(pane_lost).status == "multiplexer_failed"
    headless_failed = TrialRunObservation(
        execution_mode="headless", raw_runner_state="failed", runner_exit_code=Some(1)
    )
    assert classify_trial_outcome(headless_failed).status == "failed"
    miss = TrialRunObservation(
        execution_mode="headless",
        raw_runner_state="completed",
        runner_exit_code=Some(0),
        shim_receipt_present=True,
        cassette_miss_exceeded=True,
    )
    assert classify_trial_outcome(miss).status == "cassette_miss_failed"


@pytest.mark.parametrize(
    ("teardown_started", "ignored", "status"), [(10, True, "completed"), (30, False, "failed")]
)
def test_tier2_teardown_signal_is_ignored_only_after_idle_completion(
    teardown_started: int, ignored: bool, status: str
) -> None:
    obs = TrialRunObservation(
        execution_mode="ntm",
        raw_runner_state="completed",
        shim_receipt_present=True,
        shim_exit=Some(ShimExit(exit_code=Some(143), signal=Some(15), ended_mono_ns=Some(20))),
        teardown_marker=Some(TeardownMarker(teardown_started_mono_ns=Some(teardown_started))),
    )
    decision = classify_trial_outcome(obs)
    assert decision.ignore_shim_exit is ignored
    assert decision.status == status
    assert decision.exit_code == (Some(0) if ignored else Some(143))


# ------------------------------------------------------------------ post-trial budget

_usages = st.builds(
    TrialUsage,
    input_tokens=_opt(st.integers(min_value=0, max_value=10_000)),
    output_tokens=_opt(st.integers(min_value=0, max_value=10_000)),
    reasoning_tokens=_opt(st.integers(min_value=0, max_value=10_000)),
    usage_complete=st.booleans(),
    cost_usd=_opt(st.floats(min_value=0.0, max_value=10.0, allow_nan=False)),
    cost_complete=st.booleans(),
)


@pytest.mark.property
@given(
    usage=_usages,
    status=st.sampled_from(_STATUSES),
    receipt=st.booleans(),
    max_tokens=_opt(st.integers(min_value=1, max_value=20_000)),
    max_cost=_opt(st.floats(min_value=0.01, max_value=10.0, allow_nan=False)),
)
def test_post_trial_budget_fails_closed(
    usage: TrialUsage,
    status: tm.TraceWireStatus,
    receipt: bool,
    max_tokens: Option[int],
    max_cost: Option[float],
) -> None:
    verdict = evaluate_post_trial_budget(
        usage,
        status=status,
        shim_receipt_present=receipt,
        max_tokens=max_tokens,
        max_cost_usd=max_cost,
    )
    tokens = (
        usage.input_tokens.default_value(0)
        + usage.output_tokens.default_value(0)
        + usage.reasoning_tokens.default_value(0)
    )
    assert verdict.total_tokens == tokens
    assert verdict.estimated_cost_usd >= 0.0
    if max_tokens.is_none() and max_cost.is_none():
        assert not verdict.budget_exceeded
    if max_tokens.map(lambda cap: tokens > cap).default_value(False):
        assert verdict.budget_exceeded
    if usage.cost_usd.map2(lambda cost, cap: cost > cap, max_cost).default_value(False):
        assert verdict.budget_exceeded
    unexecuted = status in ("billing_violation", "isolation_failed")
    expected_upgrade = (
        Some("billing_violation") if verdict.budget_exceeded and not unexecuted else NOTHING
    )
    assert verdict.upgraded_status == expected_upgrade


def test_post_trial_budget_examples() -> None:
    complete = TrialUsage(input_tokens=Some(100), output_tokens=Some(50), usage_complete=True)
    under = evaluate_post_trial_budget(
        complete, status="completed", shim_receipt_present=True, max_tokens=Some(1000)
    )
    assert not under.budget_exceeded
    assert under.estimated_cost_usd == pytest.approx(100 * 15e-6 + 50 * 75e-6)
    over = evaluate_post_trial_budget(
        complete, status="completed", shim_receipt_present=True, max_tokens=Some(149)
    )
    assert over.budget_exceeded
    assert over.upgraded_status == Some("billing_violation")
    blind = evaluate_post_trial_budget(
        TrialUsage(), status="failed", shim_receipt_present=True, max_tokens=Some(1000)
    )
    assert blind.budget_exceeded  # executed with no usage telemetry: the cap cannot be proven
    never_ran = evaluate_post_trial_budget(
        TrialUsage(), status="isolation_failed", shim_receipt_present=True, max_tokens=Some(1000)
    )
    assert not never_ran.budget_exceeded
    costly = evaluate_post_trial_budget(
        TrialUsage(cost_usd=Some(2.0), cost_complete=True),
        status="completed",
        shim_receipt_present=True,
        max_cost_usd=Some(1.0),
    )
    assert costly.budget_exceeded


# ------------------------------------------------------------------ promotion gate ADT

_evidence = st.builds(
    PromotionEvidence,
    skill_id=st.just("py-testing"),
    candidate_sha256=st.sampled_from((_SHA_A, _SHA_B)),
    baseline_sha256=st.just(_SHA_B),
    lift=st.floats(min_value=-1.0, max_value=1.0, allow_nan=False),
    p_value=st.floats(min_value=0.0, max_value=1.0, allow_nan=False),
    paired_units=st.integers(min_value=0, max_value=40),
    campaign_verdict=st.sampled_from(
        ("completed", "inconclusive_quota_censored", "cassette_miss_threshold_exceeded")
    ),
    confounded_billing_path=st.booleans(),
)
_gate_policies = st.builds(
    PromotionGatePolicy,
    alpha=st.sampled_from((0.01, 0.05, 0.2)),
    min_lift=st.sampled_from((0.0, 0.1)),
    min_paired_units=st.integers(min_value=1, max_value=20),
)
_GATE_ADAPTER: TypeAdapter[GateVerdict] = TypeAdapter(GateVerdict)


@pytest.mark.property
@given(evidence=_evidence, policy=_gate_policies)
def test_gate_verdict_is_exhaustive_and_sound(
    evidence: PromotionEvidence, policy: PromotionGatePolicy
) -> None:
    verdict = evaluate_promotion_gate(evidence, policy)
    inadmissible = (
        evidence.campaign_verdict != "completed"
        or evidence.confounded_billing_path
        or evidence.candidate_sha256 == evidence.baseline_sha256
        or evidence.paired_units < policy.min_paired_units
    )
    weak = evidence.lift <= policy.min_lift or evidence.p_value > policy.alpha
    result = gate_verdict_to_result(verdict)
    match verdict:
        case GateAccepted():
            assert not inadmissible
            assert not weak
            assert verdict.kind == "accepted"
            assert (verdict.skill_id, verdict.candidate_sha256, verdict.baseline_sha256) == (
                evidence.skill_id,
                evidence.candidate_sha256,
                evidence.baseline_sha256,
            )
            assert (verdict.lift, verdict.p_value) == (evidence.lift, evidence.p_value)
            assert _ok(result) == verdict
        case GateRejected():
            assert not inadmissible
            assert weak
            assert verdict.evidence == evidence
            err = _err(result)
            assert isinstance(err, GateRejectedError)
            assert err.exit_code == NormativeExitCode.GATE_REJECTED
            assert err.reason_code == verdict.reason_code
        case GateBlocked():
            assert inadmissible
            assert verdict.evidence == evidence
            err = _err(result)
            assert isinstance(err, GateRejectedError)
            assert err.reason_code == verdict.reason_code
        case _:
            assert_never(verdict)
    assert _GATE_ADAPTER.validate_json(_GATE_ADAPTER.dump_json(verdict)) == verdict


def _gate_evidence(**overrides: object) -> PromotionEvidence:
    base: dict[str, object] = {
        "skill_id": "py-testing",
        "candidate_sha256": _SHA_A,
        "baseline_sha256": _SHA_B,
        "lift": 0.2,
        "p_value": 0.01,
        "paired_units": 12,
    }
    return PromotionEvidence.model_validate({**base, **overrides})


@pytest.mark.parametrize(
    ("overrides", "kind", "reason"),
    [
        ({}, "accepted", ""),
        ({"lift": 0.0}, "rejected", "lift_below_threshold"),
        ({"p_value": 0.5}, "rejected", "not_significant"),
        ({"lift": -0.1, "p_value": 0.5}, "rejected", "lift_below_threshold"),
        ({"paired_units": 0}, "blocked", "insufficient_paired_units"),
        ({"candidate_sha256": _SHA_B}, "blocked", "candidate_equals_baseline"),
        ({"confounded_billing_path": True}, "blocked", "confounded_billing_path"),
        (
            {"campaign_verdict": "inconclusive_quota_censored", "lift": 0.0},
            "blocked",
            "inconclusive_quota_censored",
        ),
        (
            {"campaign_verdict": "cassette_miss_threshold_exceeded", "paired_units": 0},
            "blocked",
            "cassette_miss_threshold_exceeded",
        ),
    ],
)
def test_gate_reason_precedence(overrides: dict[str, object], kind: str, reason: str) -> None:
    verdict = evaluate_promotion_gate(_gate_evidence(**overrides))
    assert verdict.kind == kind
    if not isinstance(verdict, GateAccepted):
        assert verdict.reason_code == reason


def test_gate_adt_is_closed_and_proof_token_is_not_forgeable() -> None:
    with pytest.raises(ValidationError):
        _ = _GATE_ADAPTER.validate_python({"kind": "maybe"})
    with pytest.raises(ValidationError):
        _ = GateAccepted.model_validate(
            {
                "kind": "rejected",
                "skill_id": "py-testing",
                "candidate_sha256": _SHA_A,
                "baseline_sha256": _SHA_B,
                "lift": 0.2,
                "p_value": 0.01,
            }
        )
    with pytest.raises(ValidationError):
        _ = GateBlocked.model_validate(
            {"reason_code": "lift_below_threshold", "evidence": _gate_evidence()}
        )
    with pytest.raises(ValidationError):
        _ = _gate_evidence(skill_id="Not A Skill")
    with pytest.raises(ValidationError):
        _ = _gate_evidence(p_value=1.5)


# ------------------------------------------------------------------ blind judge policy


def _blind(text: str, **overrides: object) -> jp.BlindSanitizationInput:
    return jp.BlindSanitizationInput.model_validate({"text": _red(text), **overrides})


_cased_vendor_tokens = st.tuples(
    st.sampled_from(jp.DEFAULT_VENDOR_BILLING_TOKENS), st.booleans()
).map(lambda pair: pair[0].upper() if pair[1] else pair[0])
_neutral = st.sampled_from(_NEUTRAL_WORDS)


@pytest.mark.property
@given(prefix=_neutral, token=_cased_vendor_tokens, suffix=_neutral)
def test_blind_judge_canary_rejects_every_vendor_token(
    prefix: str, token: str, suffix: str
) -> None:
    text = f"{prefix} {token} {suffix}"
    request = _blind(text)
    err = _err(jp.verify_blind_payload_canary(text, request))
    assert isinstance(err, IsolationTamperError)
    assert err.exit_code == NormativeExitCode.ISOLATION_TAMPER
    assert err.reason_code == "judge_canary_vendor_leak"
    payload = _ok(jp.build_blind_payload(request))
    assert payload.text == f"{prefix} {jp.VENDOR_PLACEHOLDER} {suffix}"
    assert payload.canary_verified is True


@pytest.mark.property
@given(words=st.lists(st.one_of(_neutral, _cased_vendor_tokens), min_size=1, max_size=12))
def test_blind_judge_sanitization_removes_all_tokens_and_is_idempotent(words: list[str]) -> None:
    request = _blind(" ".join(words))
    sanitized = jp.sanitize_for_blind_judge(request)
    tokens = frozenset(jp.DEFAULT_VENDOR_BILLING_TOKENS)
    assert not any(word.lower() in tokens for word in sanitized.split(" "))
    assert len(sanitized.split(" ")) == len(words)
    assert _ok(jp.verify_blind_payload_canary(sanitized, request)) is None
    assert jp.sanitize_for_blind_judge(_blind(sanitized)) == sanitized


def test_blind_judge_replaces_paths_ids_models_and_keeps_baseline_vocabulary() -> None:
    blinding: dict[str, object] = {
        "workspace_paths": ("/work/ws-1",),
        "trial_root_paths": ("/work/trial-9",),
        "candidate_ids": ("cand-7",),
        "model_names": ("model-zeta",),
    }
    text = "wrote /work/ws-1/src/a.py and /work/trial-9/out for cand-7 using model-zeta"
    request = _blind(text, **blinding)
    assert jp.sanitize_for_blind_judge(request) == (
        "wrote <WORKSPACE>/src/a.py and <TRIAL_ROOT>/out for [CANDIDATE] using [REDACTED_VENDOR]"
    )
    kept = _blind("compare claude with baseline", baseline_texts=("Compare Claude outputs",))
    assert jp.sanitize_for_blind_judge(kept) == "compare claude with baseline"
    assert _ok(jp.build_blind_payload(kept)).text == "compare claude with baseline"
    tmp_path = _blind("log at /private/tmp/art-eval-abc123/run/out.txt done")
    assert jp.sanitize_for_blind_judge(tmp_path) == "log at <TRIAL_ROOT> done"
    joined = _blind("run claude_session and my-codex-run but not claudette")
    assert jp.sanitize_for_blind_judge(joined) == (
        "run [REDACTED_VENDOR]_session and my-[REDACTED_VENDOR]-run but not claudette"
    )
    assert _err(jp.verify_blind_payload_canary("id claude_session", joined)).reason_code == (
        "judge_canary_vendor_leak"
    )


@pytest.mark.parametrize(
    ("leak", "reason"),
    [
        ("see /work/ws-1/notes.md", "judge_canary_path_leak"),
        ("see /tmp/art-eval-abc123/file", "judge_canary_path_leak"),
        ("picked cand-7 here", "judge_canary_id_leak"),
        ("ran on model-zeta today", "judge_canary_model_leak"),
        ("the Codex answer", "judge_canary_vendor_leak"),
        ("value s3cr3t-canary-value here", "judge_canary_secret_leak"),
    ],
)
def test_blind_judge_canary_reason_codes(leak: str, reason: str) -> None:
    request = _blind(
        "placeholder",
        workspace_paths=("/work/ws-1",),
        candidate_ids=("cand-7",),
        model_names=("model-zeta",),
    )
    result = jp.verify_blind_payload_canary(
        leak, request, secret_canaries=("s3cr3t-canary-value", "abc")
    )
    err = _err(result)
    assert isinstance(err, IsolationTamperError)
    assert err.reason_code == reason
    assert "s3cr3t-canary-value" not in err.model_dump_json()
    clean = jp.verify_blind_payload_canary(
        "abc alpha result", request, secret_canaries=("s3cr3t-canary-value", "abc")
    )
    assert _ok(clean) is None  # canaries shorter than 6 characters are ignored


@pytest.mark.parametrize(
    "overrides",
    [
        {"candidate_ids": ("CANDIDATE",)},
        {"model_names": ("TRIAL_ROOT",)},
        {"vendor_tokens": ("workspace",)},
        {"text": "raw unsealed text"},
    ],
)
def test_blind_input_rejects_placeholder_collisions_and_raw_text(
    overrides: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        _ = jp.BlindSanitizationInput.model_validate({"text": _red("alpha"), **overrides})


@pytest.mark.property
@given(
    judges=st.lists(st.sampled_from(_FAMILIES), max_size=5).map(tuple),
    subjects=st.lists(st.sampled_from(_FAMILIES), max_size=3).map(tuple),
)
def test_vendor_blind_panel_requires_size_subjects_and_disjoint_families(
    judges: tuple[VendorFamily, ...], subjects: tuple[VendorFamily, ...]
) -> None:
    result = jp.assert_vendor_blind_judge(judge_families=judges, subject_families=subjects)
    if len(judges) < jp.MIN_JUDGE_PANEL_SIZE:
        expected = "judge_panel_too_small"
    elif not subjects:
        expected = "judge_subject_vendor_unknown"
    elif frozenset(judges) & frozenset(subjects):
        expected = "judge_vendor_conflict"
    else:
        verdict = _ok(result)
        assert verdict.panel_size == len(judges)
        assert verdict.vendor_blind is True
        assert frozenset(verdict.judge_families).isdisjoint(verdict.subject_families)
        return
    err = _err(result)
    assert isinstance(err, SchemaUsageError)
    assert err.reason_code == expected


# ------------------------------------------------------------------ assertions

_SPEC_ADAPTER: TypeAdapter[asr.AssertionSpec] = TypeAdapter(asr.AssertionSpec)
_JSON_DOC = '{"a": {"b": [1, 2, {"c": "x"}]}, "n": 1, "flag": true, "z": null}'


def _evidence_of(text: str, exit_code: Option[int] = NOTHING) -> asr.AssertionEvidence:
    return asr.AssertionEvidence(output_text=_red(text), exit_code=exit_code)


@pytest.mark.property
@given(text=st.text(max_size=40), needle=st.text(min_size=1, max_size=4), negate=st.booleans())
def test_contains_assertion_matches_substring_semantics(
    text: str, needle: str, negate: bool
) -> None:
    evidence = _evidence_of(text)
    exact = asr.ContainsAssertion(assertion_id="c1", needle=needle, negate=negate)
    verdict = asr.evaluate_assertion(exact, evidence)
    assert verdict.passed == ((needle in text) != negate)
    assert verdict.reason_code == ("matched" if needle in text else "not_matched")
    folded = asr.ContainsAssertion(assertion_id="c2", needle=needle, case_sensitive=False)
    assert asr.evaluate_assertion(folded, evidence).passed == (needle.casefold() in text.casefold())
    report = asr.evaluate_assertions((exact, folded), evidence)
    assert report.passed_count + report.failed_count == 2
    assert report.all_passed == all(item.passed for item in report.verdicts)


@pytest.mark.parametrize(
    ("path", "mode", "expected", "passed", "reason"),
    [
        ("$.a.b[2].c", "equals", "x", True, "matched"),
        ("$.a.b[2].c", "equals", "y", False, "not_matched"),
        ("$.a.b[9]", "exists", None, False, "not_matched"),
        ("$.a.missing", "exists", None, False, "not_matched"),
        ("$.z", "exists", None, True, "matched"),
        ("$.z", "equals", None, True, "matched"),
        ("$.n", "equals", 1, True, "matched"),
        ("$.n", "equals", True, False, "not_matched"),
        ("$.flag", "equals", 1, False, "not_matched"),
        ("$.flag", "equals", True, True, "matched"),
        ("$", "exists", None, True, "matched"),
    ],
)
def test_json_path_assertion_without_bool_int_confusion(
    path: str, mode: str, expected: object, passed: bool, reason: str
) -> None:
    spec = asr.JsonPathAssertion.model_validate(
        {"assertion_id": "j1", "path": path, "mode": mode, "expected": expected}
    )
    verdict = asr.evaluate_assertion(spec, _evidence_of(_JSON_DOC))
    assert (verdict.passed, verdict.reason_code) == (passed, reason)


def test_indeterminate_probes_fail_even_when_negated() -> None:
    not_json = _evidence_of("not json")
    json_spec = asr.JsonPathAssertion(assertion_id="j1", path="$.a", negate=True)
    verdict = asr.evaluate_assertion(json_spec, not_json)
    assert (verdict.passed, verdict.reason_code) == (False, "invalid_json")
    exit_spec = asr.ExitCodeAssertion(assertion_id="e1", expected=0, negate=True)
    verdict = asr.evaluate_assertion(exit_spec, not_json)
    assert (verdict.passed, verdict.reason_code) == (False, "exit_code_unavailable")
    assert asr.evaluate_assertion(exit_spec, _evidence_of("x", Some(3))).passed
    assert not asr.evaluate_assertion(exit_spec, _evidence_of("x", Some(0))).passed


def test_regex_file_and_report_examples() -> None:
    evidence = asr.AssertionEvidence(
        output_text=_red("fail\nOK"), exit_code=Some(0), existing_files=frozenset({"out/a.txt"})
    )
    specs: tuple[asr.AssertionSpec, ...] = (
        asr.RegexAssertion(assertion_id="r1", pattern="^ok$", ignore_case=True, multiline=True),
        asr.RegexAssertion(assertion_id="r2", pattern="^ok$", ignore_case=True),
        asr.FileExistsAssertion(assertion_id="f1", path="out/a.txt"),
        asr.FileExistsAssertion(assertion_id="f2", path="out/b.txt", negate=True),
        asr.ExitCodeAssertion(assertion_id="e1"),
    )
    report = asr.evaluate_assertions(specs, evidence)
    assert tuple(item.passed for item in report.verdicts) == (True, False, True, True, True)
    assert (report.passed_count, report.failed_count, report.all_passed) == (4, 1, False)
    empty = asr.evaluate_assertions((), evidence)
    assert (empty.passed_count, empty.failed_count, empty.all_passed) == (0, 0, False)
    for spec in specs:
        assert _SPEC_ADAPTER.validate_json(_SPEC_ADAPTER.dump_json(spec)) == spec


def test_assertion_models_reject_invalid_input() -> None:
    with pytest.raises(ValidationError):
        _ = asr.RegexAssertion(assertion_id="r1", pattern="(")
    with pytest.raises(ValidationError):
        _ = asr.RegexAssertion(assertion_id="r1", pattern="a" * (asr.MAX_REGEX_PATTERN_LENGTH + 1))
    with pytest.raises(ValidationError):
        _ = asr.JsonPathAssertion(assertion_id="j1", path="a.b")
    with pytest.raises(ValidationError):
        _ = asr.FileExistsAssertion(assertion_id="f1", path="../escape")
    with pytest.raises(ValidationError):
        _ = asr.ExitCodeAssertion(assertion_id="e1", expected=256)
    with pytest.raises(ValidationError):
        _ = _SPEC_ADAPTER.validate_python({"kind": "shell", "assertion_id": "s1"})
    with pytest.raises(ValidationError):
        _ = asr.AssertionEvidence.model_validate({"output_text": "raw unsealed text"})
    with pytest.raises(ValidationError):
        _ = asr.AssertionReport(verdicts=(), passed_count=0, failed_count=0, all_passed=True)


# ------------------------------------------------------------------ trace models

_TRIAL_ID = TrialId("trial-1")
_ARM_SCOPE: dict[str, object] = {
    "trial_id": _TRIAL_ID,
    "campaign_id": CampaignId("campaign-1"),
    "arm_id": ArmId("treatment"),
    "task_id": TaskId("task-1"),
    "harness": "claude",
}


def _trial_record() -> tm.TrialRecord:
    return tm.TrialRecord.model_validate(
        {
            **_ARM_SCOPE,
            "auth_mode": "subscription",
            "execution_mode": "headless",
            "status": "completed",
            "started_wall_ns": 10,
            "ended_wall_ns": 20,
            "duration_ms": 0.5,
        }
    )


def _span(**overrides: object) -> tm.SpanRecord:
    base: dict[str, object] = {
        **_ARM_SCOPE,
        "trace_id": "trace-1",
        "span_id": "span-1",
        "span_kind": "chat",
        "name": _red("chat"),
        "source_layer": "otel",
        "start_wall_ns": 10,
        "end_wall_ns": 20,
        "duration_ms": 0.5,
        "status": "ok",
    }
    return tm.SpanRecord.model_validate({**base, **overrides})


def test_trace_rows_require_redaction_and_consistent_windows() -> None:
    trace = tm.FourLayerTrialTrace(trial=_trial_record(), spans=(_span(),))
    counts = tm.trace_row_counts(trace)
    assert frozenset(counts.keys()) == frozenset(tm.TRACE_TABLE_NAMES)
    assert (counts["spans"], sum(counts.values())) == (1, 2)
    dumped = trace.model_dump_json()
    assert '"redaction_applied":true' in dumped
    assert '"name":"chat"' in dumped
    with pytest.raises(ValidationError):  # JSON text cannot mint the sealed RedactedStr
        _ = tm.FourLayerTrialTrace.model_validate_json(dumped)
    for bad in (
        {"name": "raw unsealed span name"},
        {"redaction_applied": False},
        {"end_wall_ns": 5},
        {"parent_span_id": Some("span-1")},
        {"harness": "unknown-cli"},
    ):
        with pytest.raises(ValidationError):
            _ = _span(**bad)
    with pytest.raises(ValidationError):
        _ = tm.FourLayerTrialTrace(trial=_trial_record(), spans=(_span(), _span()))
    with pytest.raises(ValidationError):
        _ = tm.FourLayerTrialTrace(
            trial=_trial_record(), spans=(_span(trial_id=TrialId("other-trial")),)
        )


def test_trace_file_diff_and_mcp_call_invariants() -> None:
    added = tm.FileDiffRecord(
        trial_id=_TRIAL_ID, rel_path="src/a.py", change_kind="added", after_sha256=Some(_SHA_A)
    )
    assert added.before_sha256 == NOTHING
    with pytest.raises(ValidationError):
        _ = tm.FileDiffRecord(
            trial_id=_TRIAL_ID,
            rel_path="src/a.py",
            change_kind="modified",
            after_sha256=Some(_SHA_A),
        )
    with pytest.raises(ValidationError):
        _ = tm.FileDiffRecord(trial_id=_TRIAL_ID, rel_path="/abs/a.py", change_kind="deleted")
    mcp: dict[str, object] = {
        "trial_id": _TRIAL_ID,
        "server_name": "docs",
        "seq": 0,
        "recv_wall_ns": 1,
        "recv_mono_ns": 1,
        "duration_ms": 0.1,
        "method": "tools/call",
        "match_tier": "miss",
        "cassette_miss": True,
        "is_error": False,
    }
    assert tm.McpCallRecord.model_validate(mcp).cassette_miss
    with pytest.raises(ValidationError):
        _ = tm.McpCallRecord.model_validate({**mcp, "match_tier": "exact"})


# ------------------------------------------------------------------ planner

_BINARY = pl.PinnedBinaryIdentity(
    real_binary="/nix/store/pinned/bin/claude",
    sha256=_SHA_A,
    size=1024,
    mtime_ns=1,
    effective_pin_mode="nix",
)
_API_KEY_AUTH = ApiKeyAuth(
    api_key_ref="keychain:eval-metered", budget=FiniteBudget(max_cost_usd=Some(2.5))
)


def _capability(skip_pattern: Option[str] = NOTHING) -> HarnessCapability:
    return HarnessCapability(
        harness="claude",
        binary_name="claude",
        auth=AuthCapability(
            vendor_family="anthropic",
            harness_home_env=Some("CLAUDE_CONFIG_DIR"),
            subscription_env_vars=("CLAUDE_CODE_OAUTH_TOKEN",),
            api_key_env_var="ANTHROPIC_API_KEY",
            provider_base_url_env=Some("ANTHROPIC_BASE_URL"),
            scrubbed_env_vars=("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"),
            metered_env_prefixes=("ACME_METERED_",),
        ),
        system_prompt=SystemPromptCapability(
            append=SystemPromptModeRule(flags=("--append-system-prompt", "{text}")),
            replace=SystemPromptModeRule(
                flags=("--system-prompt-file", "{path}"),
                write_rel_path=Some("prompts/{agent_slug}.md"),
                agent_flag=Some("--agent"),
            ),
        ),
        otel=OtelCapability(
            delivery="env_http",
            protocol="http/json",
            env_vars=HashTrieMap({"OTEL_TRACES_EXPORTER": "otlp"}),
        ),
        transcript=TranscriptCapability(session_rel_dir="projects"),
        headless=HeadlessInvocationSpec(
            base_flags=("--output-format", "json"),
            skip_effort_when_model_matches=skip_pattern,
            max_calls_flag=Some("--max-turns"),
            max_cost_flag=Some("--max-budget-usd"),
            plugin_dir_flag=Some("--plugin-dir"),
            mcp_config_flag=("--mcp-config", "{path}"),
        ),
    )


def _request(**overrides: object) -> pl.TrialPlanRequest:
    base: dict[str, object] = {
        "trial_id": _TRIAL_ID,
        "prompt": "Say hi",
        "model": "claude-sonnet-5-5",
        "effort": Some("high"),
        "auth": SubscriptionAuth(),
        "binary": _BINARY,
        "trial_root": "/t",
        "home_dir": "/t/home",
        "harness_home_dir": "/t/home/.claude",
        "shim_bin_dir": "/t/bin",
        "workspace_dir": "/t/ws",
        "trace_dir": "/t/trace",
    }
    return pl.TrialPlanRequest.model_validate({**base, **overrides})


def _load_manifest(name: str) -> HarnessCapability:
    def tupleize(node: object) -> object:
        if isinstance(node, list):
            return tuple(tupleize(item) for item in node)
        if isinstance(node, dict):
            return {key: tupleize(value) for key, value in node.items()}
        return node

    text = (
        importlib.resources.files("artagon_eval_core.data.harnesses")
        .joinpath(f"{name}.yaml")
        .read_text(encoding="utf-8")
    )
    return HarnessCapability.model_validate(tupleize(yaml.safe_load(text)))


def _adjacent(argv: tuple[str, ...], flag: str, value: str) -> bool:
    return (flag, value) in tuple(itertools.pairwise(argv))


def test_planner_builds_a_deterministic_subscription_plan() -> None:
    request = _request(
        host_env=HashTrieMap({"PATH": "/usr/local/bin", "LANG": "C", "USER": "eval"}),
        otlp_endpoint=Some("http://127.0.0.1:4318"),
    )
    plan = _ok(pl.build_trial_plan(request, _capability()))
    assert _ok(pl.build_trial_plan(request, _capability())) == plan
    assert pl.TrialPlan.model_validate_json(plan.model_dump_json()) == plan
    assert plan.argv == (
        "/t/bin/claude",
        "-p",
        "Say hi",
        "--output-format",
        "json",
        "--model",
        "claude-sonnet-5-5",
        "--effort",
        "high",
    )
    assert (plan.cwd, plan.harness, plan.binary) == ("/t/ws", "claude", _BINARY)
    env = plan.env
    assert env["PATH"] == "/t/bin:/usr/local/bin"
    assert (env["HOME"], env["LANG"], env["USER"]) == ("/t/home", "C", "eval")
    assert env["CLAUDE_CONFIG_DIR"] == "/t/home/.claude"
    assert env["OTEL_TRACES_EXPORTER"] == "otlp"
    assert env["OTEL_EXPORTER_OTLP_ENDPOINT"] == "http://127.0.0.1:4318"
    assert "KEYCHAIN_DISABLE" not in env
    assert plan.secret_env_keys == ("CLAUDE_CODE_OAUTH_TOKEN",)
    assert not frozenset(plan.secret_env_keys) & frozenset(env.keys())
    assert plan.mcp_config_path == NOTHING
    assert plan.system_prompt_path == NOTHING


def test_planner_api_key_plan_names_the_secret_and_disables_keyring() -> None:
    request = _request(
        auth=_API_KEY_AUTH, host_env=HashTrieMap({"USER": "eval"}), max_calls=Some(7)
    )
    plan = _ok(pl.build_trial_plan(request, _capability()))
    assert plan.secret_env_keys == ("ANTHROPIC_API_KEY",)
    assert "ANTHROPIC_API_KEY" not in plan.env
    assert "ANTHROPIC_API_KEY" not in plan.scrubbed_env_keys
    assert plan.scrubbed_env_keys == ("ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN")
    assert (plan.env["KEYCHAIN_DISABLE"], plan.env["DBUS_SESSION_BUS_ADDRESS"]) == ("1", "")
    assert "USER" not in plan.env
    assert _adjacent(plan.argv, "--max-budget-usd", "2.5")
    assert _adjacent(plan.argv, "--max-turns", "7")
    assert "keychain:eval-metered" not in plan.model_dump_json()
    unguarded = _request(auth=_API_KEY_AUTH, injected_env=HashTrieMap({"KEYCHAIN_DISABLE": "0"}))
    err = _err(pl.build_trial_plan(unguarded, _capability()))
    assert isinstance(err, BillingGuardError)
    assert err.reason_code == "canary_keyring_ipc_enabled"


def test_planner_system_prompt_modes_and_agent_slug() -> None:
    capability = _capability()
    append = _request(system_prompt_mode="append", system_prompt_text=Some("Be terse"))
    assert _adjacent(
        _ok(pl.build_trial_plan(append, capability)).argv, "--append-system-prompt", "Be terse"
    )
    replace = _request(
        system_prompt_mode="replace",
        system_prompt_text=Some("Be terse"),
        agent_name=Some("My Agent!"),
        plugin_dirs=("/t/plugins/a",),
    )
    plan = _ok(pl.build_trial_plan(replace, capability))
    path = "/t/home/.claude/prompts/my-agent.md"
    assert plan.system_prompt_path == Some(path)
    assert _adjacent(plan.argv, "--system-prompt-file", path)
    assert _adjacent(plan.argv, "--agent", "my-agent")
    assert _adjacent(plan.argv, "--plugin-dir", "/t/plugins/a")
    unresolved = _err(pl.build_trial_plan(_request(system_prompt_mode="append"), capability))
    assert isinstance(unresolved, SchemaUsageError)
    assert unresolved.reason_code == "planner_system_prompt_unresolved"


def test_planner_mcp_plans_and_effort_skip_pattern() -> None:
    servers: tuple[McpServerSpec, ...] = (
        StdioMcpServer(name="fs", command=Some("mcp-fs"), args=("--root", "/t/ws")),
        CassetteReplayMcpServer(name="docs", cassette_path="cassettes/docs.json"),
    )
    plan = _ok(pl.build_trial_plan(_request(mcp_servers=servers), _capability()))
    assert plan.mcp_config_path == Some("/t/mcp.json")
    assert _adjacent(plan.argv, "--mcp-config", "/t/mcp.json")
    assert plan.mcp_servers[0].command == ("mcp-fs", "--root", "/t/ws")
    assert plan.mcp_servers[1].transport == "cassette_replay"
    assert plan.mcp_servers[1].cassette_path == Some("cassettes/docs.json")
    duplicate = (servers[0], StdioMcpServer(name="fs", command=Some("other")))
    mock_only = (StdioMcpServer(name="mock", mode="mock"),)
    for bad_servers in (duplicate, mock_only):
        err = _err(pl.build_trial_plan(_request(mcp_servers=bad_servers), _capability()))
        assert err.reason_code == "unsupported_mcp_mode"
    skipping = _capability(Some("(?i)-(?:low|high)$"))
    assert "--effort" not in _ok(pl.build_trial_plan(_request(model="gem-3-HIGH"), skipping)).argv
    assert "--effort" in _ok(pl.build_trial_plan(_request(model="gem-3"), skipping)).argv
    broken = _err(pl.build_trial_plan(_request(), _capability(Some("("))))
    assert broken.reason_code == "planner_invalid_capability_pattern"


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"host_env": HashTrieMap({"AWS_PROFILE": "dev"})}, "planner_host_env_not_allowlisted"),
        ({"injected_env": HashTrieMap({"MY_PASSWORD": "hunter-two"})}, "planner_secret_env_value"),
        ({"injected_env": HashTrieMap({"X_AUTHORIZATION": "v"})}, "planner_secret_env_value"),
    ],
)
def test_planner_rejects_unsafe_env_inputs(overrides: dict[str, object], reason: str) -> None:
    err = _err(pl.build_trial_plan(_request(**overrides), _capability()))
    assert isinstance(err, SchemaUsageError)
    assert err.reason_code == reason
    assert "hunter-two" not in err.model_dump_json()


@pytest.mark.property
@given(
    name=st.sampled_from(
        (*METERED_BILLING_ENV_VARS, "ANTHROPIC_BEDROCK_REGION", "ACME_METERED_ON")
    ),
    value=st.text(alphabet=string.ascii_letters + string.digits, min_size=1, max_size=12),
    via_mcp=st.booleans(),
)
def test_planner_billing_guard_blocks_metered_env_under_subscription(
    name: str, value: str, via_mcp: bool
) -> None:
    leak = HashTrieMap({name: f"metered-{value}"})
    is_global = bool(detect_metered_billing_env(leak))
    if via_mcp and is_global:
        server = HttpMcpServer(name="remote", url="https://mcp.example.invalid/rpc", env=leak)
        request = _request(mcp_servers=(server,))
    else:
        request = _request(injected_env=leak)
    err = _err(pl.build_trial_plan(request, _capability()))
    assert isinstance(err, BillingGuardError)
    assert err.exit_code == NormativeExitCode.BILLING_GUARD
    assert err.reason_code == "canary_subscription_metered_env"
    assert err.offending_vars == (name,)
    assert f"metered-{value}" not in err.model_dump_json()


@pytest.mark.property
@given(
    injected=st.dictionaries(
        st.integers(min_value=0, max_value=99).map(lambda n: f"EVAL_VAR_{n}"),
        st.text(alphabet=string.printable, max_size=16),
        max_size=4,
    ),
    ambient=st.frozensets(st.sampled_from(METERED_BILLING_ENV_VARS), max_size=6),
)
def test_planner_subscription_plan_never_carries_metered_env(
    injected: dict[str, str], ambient: frozenset[str]
) -> None:
    request = _request(
        injected_env=HashTrieMap(injected), host_env_names=ambient | frozenset({"HOME", "SHELL"})
    )
    plan = _ok(pl.build_trial_plan(request, _capability()))
    assert detect_metered_billing_env(plan.env) == ()
    assert frozenset(plan.env.keys()).isdisjoint(plan.scrubbed_env_keys)
    assert ambient <= frozenset(plan.scrubbed_env_keys)
    assert "SHELL" not in plan.scrubbed_env_keys
    assert plan.scrubbed_env_keys == tuple(sorted(plan.scrubbed_env_keys))
    for key, value in injected.items():
        assert plan.env[key] == value


def test_planner_billing_guard_argv_and_empty_values() -> None:
    forbidden = _err(pl.build_trial_plan(_request(extra_args=("--api-key=abc",)), _capability()))
    assert isinstance(forbidden, BillingGuardError)
    assert forbidden.reason_code == "subscription_forbidden_argv"
    harmless = _request(extra_args=("--verbose",), injected_env=HashTrieMap({"OPENAI_ORG_ID": ""}))
    plan = _ok(pl.build_trial_plan(harmless, _capability()))
    assert plan.argv[-1] == "--verbose"
    assert detect_metered_billing_env(plan.env) == ()


@pytest.mark.parametrize("name", _HARNESS_NAMES)
def test_planner_plans_every_catalog_harness_under_subscription(name: str) -> None:
    capability = _load_manifest(name)
    plan = _ok(pl.build_trial_plan(_request(model="vendor-model-high"), capability))
    assert plan.harness == name
    assert plan.argv[0] == f"/t/bin/{capability.binary_name}"
    assert plan.argv.count("Say hi") == 1
    assert "vendor-model-high" in plan.argv
    assert detect_metered_billing_env(plan.env) == ()
    assert frozenset(plan.env.keys()).isdisjoint(plan.scrubbed_env_keys)
    assert frozenset(plan.env.keys()).isdisjoint(plan.secret_env_keys)
    leak = _request(injected_env=HashTrieMap({"OPENAI_API_KEY": "metered-value"}))
    err = _err(pl.build_trial_plan(leak, capability))
    assert isinstance(err, BillingGuardError)
    assert err.offending_vars == ("OPENAI_API_KEY",)


@pytest.mark.property
@given(raw=st.text(max_size=40))
def test_agent_slug_is_safe_and_idempotent(raw: str) -> None:
    slug = pl.sanitize_agent_slug(raw)
    assert re.fullmatch(r"[a-z0-9_-]+", slug) is not None
    assert not slug.startswith("-")
    assert not slug.endswith("-")
    assert pl.sanitize_agent_slug(slug) == slug


@pytest.mark.parametrize("module", _PURE_MODULES)
def test_lane_domain_modules_import_no_io_or_cli_packages(module: str) -> None:
    source = (
        importlib.resources.files("artagon_eval_core.domain")
        .joinpath(f"{module}.py")
        .read_text(encoding="utf-8")
    )
    nodes = tuple(ast.walk(ast.parse(source)))
    imported = {
        alias.name.split(".")[0]
        for node in nodes
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {
        node.module.split(".")[0]
        for node in nodes
        if isinstance(node, ast.ImportFrom) and node.module is not None
    }
    assert not imported & _IMPURE_IMPORTS
    assert "type: ignore" not in source
    assert "model_copy" not in source
