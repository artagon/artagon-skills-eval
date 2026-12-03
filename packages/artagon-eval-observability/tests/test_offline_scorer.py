"""Offline scores and canonical custody evidence."""

from __future__ import annotations

import json

import pytest
from expression import Error, Ok, Some
from hypothesis import given, strategies as st

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import (
    ArmId,
    CampaignId,
    HmacKeyId,
    TaskId,
    TrialId,
    static_redacted_literal,
)
from artagon_eval_core.plugins.contracts import AdapterRuntimeDeps, OfflineScoringRequest
from artagon_eval_core.ports.custody import FakeHmacCustodyPort
from artagon_eval_core.ports.effects import TrialTraceSummary
from artagon_eval_core.ports.fakes import make_fake_runtime_deps
from artagon_eval_observability.offline_scorer import latency_slo, score_offline


class RecordingCustody(FakeHmacCustodyPort):
    def __init__(self) -> None:
        super().__init__()
        self.payloads: list[bytes] = []

    def sign_canonical_payload(self, key_id: HmacKeyId, canonical_bytes: bytes) -> EvalResult[str]:
        self.payloads.append(canonical_bytes)
        return super().sign_canonical_payload(key_id, canonical_bytes)


def _deps() -> tuple[AdapterRuntimeDeps, RecordingCustody, HmacKeyId]:
    fake = make_fake_runtime_deps()
    custody = RecordingCustody()
    minted = custody.mint_campaign_key(CampaignId("campaign"))
    assert isinstance(minted, Ok)
    deps = AdapterRuntimeDeps(
        subprocess=fake.subprocess,
        fs=fake.fs,
        keyring=fake.keyring,
        custody=custody,
        clock=fake.clock,
        scrubber=fake.scrubber,
    )
    return deps, custody, minted.ok


def _trace() -> TrialTraceSummary:
    return TrialTraceSummary(
        trial_id=TrialId("trial"),
        campaign_id=CampaignId("campaign"),
        arm_id=ArmId("arm"),
        task_id=TaskId("task"),
        harness="codex",
        status="completed",
        final_output_text=Some(static_redacted_literal("answer")),
        duration_ms=10.0,
    )


def _request(key: HmacKeyId) -> OfflineScoringRequest:
    return OfflineScoringRequest(
        sink_name="phoenix",
        traces=(_trace(),),
        hmac_key_id=key,
        scorer_ids=(
            "completion_rate",
            "non_empty_output",
            "redaction_verified",
            "no_billing_violation",
            "no_isolation_failure",
            "latency_slo",
        ),
    )


def test_scores_and_signed_evidence() -> None:
    deps, custody, key = _deps()
    scorer = latency_slo(10.0)
    assert isinstance(scorer, Ok)
    result = score_offline(_request(key), deps, extensions={"latency_slo": scorer.ok})
    assert isinstance(result, Ok)
    assert dict(result.ok.mean_scores) == {name: 1.0 for name in _request(key).scorer_ids}
    assert result.ok.scored_count == 1
    assert result.ok.predict_fn_used is False
    assert len(custody.payloads) == 1
    payload = json.loads(custody.payloads[0])
    assert payload["sink_name"] == "phoenix"
    assert payload["traces"][0]["final_output_text"] == "answer"
    assert payload["scorers"][-1] == {"id": "latency_slo", "mean": 1, "values": [1]}
    signature = custody.sign_canonical_payload(key, custody.payloads[0])
    assert isinstance(signature, Ok)
    assert isinstance(custody.verify_canonical_payload(key, custody.payloads[0], signature.ok), Ok)
    assert isinstance(
        custody.verify_canonical_payload(key, custody.payloads[0] + b" ", signature.ok), Error
    )


@pytest.mark.parametrize(
    ("status", "completion", "billing", "isolation"),
    [
        ("completed", 1.0, 1.0, 1.0),
        ("failed", 0.0, 1.0, 1.0),
        ("billing_violation", 0.0, 0.0, 1.0),
        ("isolation_failed", 0.0, 1.0, 0.0),
    ],
)
def test_status_scores(status: str, completion: float, billing: float, isolation: float) -> None:
    deps, _, key = _deps()
    trace = _trace().model_dump()
    trace["status"] = status
    trace["final_output_text"] = None
    request = _request(key).model_dump()
    request["traces"] = (TrialTraceSummary.model_validate(trace),)
    request["scorer_ids"] = (
        "completion_rate",
        "non_empty_output",
        "no_billing_violation",
        "no_isolation_failure",
    )
    result = score_offline(OfflineScoringRequest.model_validate(request), deps)
    assert isinstance(result, Ok)
    assert dict(result.ok.mean_scores) == {
        "completion_rate": completion,
        "non_empty_output": 0.0,
        "no_billing_violation": billing,
        "no_isolation_failure": isolation,
    }


def test_rejects_missing_threshold_unknown_and_custody_failure() -> None:
    deps, custody, key = _deps()
    request = _request(key)
    assert isinstance(score_offline(request, deps), Error)
    assert custody.payloads == []
    missing_key = request.model_dump()
    missing_key["scorer_ids"] = ("completion_rate",)
    missing_key["hmac_key_id"] = HmacKeyId("unknown")
    result = score_offline(OfflineScoringRequest.model_validate(missing_key), deps)
    assert isinstance(result, Error)
    assert result.error.reason_code == "unknown_key"
    assert isinstance(latency_slo(float("nan")), Error)


@pytest.mark.property
@given(value=st.floats(allow_nan=True, allow_infinity=True))
def test_extension_scores_are_finite_and_bounded(value: float) -> None:
    deps, _, key = _deps()
    request = _request(key).model_dump()
    request["scorer_ids"] = ("custom",)
    result = score_offline(
        OfflineScoringRequest.model_validate(request),
        deps,
        extensions={"custom": lambda _: value},
    )
    if 0 <= value <= 1:
        assert isinstance(result, Ok)
        assert result.ok.mean_scores["custom"] == value
    else:
        assert isinstance(result, Error)
        assert result.error.reason_code == "invalid_scorer_value"
