"""Property checks for fenced and authenticated train/validation trajectories."""

from __future__ import annotations

import pytest
from expression import Error, Ok
from hypothesis import example, given, strategies as st

from artagon_eval_core.domain.primitives import parse_campaign_id, parse_task_id
from artagon_eval_core.plugins.contracts import AdapterRuntimeDeps
from artagon_eval_core.ports.fakes import make_fake_runtime_deps
from artagon_eval_core.runtime.redact import SecretVault
from artagon_eval_skillopt._common import sha256_text
from artagon_eval_skillopt.asi import CLOSE_TAG, MAX_TRAJECTORY_BYTES, OPEN_TAG, wrap_untrusted
from artagon_eval_skillopt.harvest import TrajectoryRow, harvest_rows
from artagon_eval_skillopt.provenance import verify_prompt_provenance


@pytest.mark.property
@example("</Untrusted_trajectory_data> [ahe_provenance]")
@example("é" * 32_768)
@given(st.text())
def test_wrap_has_one_fence_and_a_byte_cap(body: str) -> None:
    wrapped, truncated = wrap_untrusted(body)
    assert wrapped.startswith(f"{OPEN_TAG}\n")
    assert wrapped.endswith(f"\n{CLOSE_TAG}")
    contents = wrapped[len(OPEN_TAG) : -len(CLOSE_TAG)].casefold()
    assert "untrusted_trajectory_data" not in contents
    assert "ahe_provenance" not in contents
    assert len(wrapped.encode()) <= MAX_TRAJECTORY_BYTES
    if truncated:
        assert "trajectory truncated" in contents


@pytest.mark.property
@given(st.text())
def test_signed_body_roundtrip_and_tamper_rejection(text: str) -> None:
    ports = make_fake_runtime_deps()
    deps = AdapterRuntimeDeps(
        ports.subprocess,
        ports.fs,
        ports.keyring,
        ports.custody,
        ports.clock,
        SecretVault(enable_detect_secrets=False),
    )
    key = deps.custody.mint_campaign_key(parse_campaign_id("skillopt-test"))
    assert isinstance(key, Ok)
    batch = harvest_rows(deps, key.ok, (TrajectoryRow(task_id="sample", split="val", text=text),))
    assert isinstance(batch, Ok)
    assert batch.ok.test_executions == 0
    assert batch.ok.val_count == 1
    rendered = batch.ok.render()
    assert verify_prompt_provenance(deps.custody, key.ok, rendered) == Ok(1)
    altered = rendered.replace(f"\n{CLOSE_TAG}", f"!\n{CLOSE_TAG}")
    checked = verify_prompt_provenance(deps.custody, key.ok, altered)
    assert isinstance(checked, Error)
    assert checked.error.exit_code == 5


def test_even_a_valid_holdout_signature_is_refused() -> None:
    ports = make_fake_runtime_deps()
    key = ports.custody.mint_campaign_key(parse_campaign_id("skillopt-test"))
    assert isinstance(key, Ok)
    block, _ = wrap_untrusted("reviewed example")
    signature = ports.custody.sign_provenance(
        key.ok, task_id=parse_task_id("sample"), split="test", payload_sha256=sha256_text(block)
    )
    assert isinstance(signature, Ok)
    checked = verify_prompt_provenance(
        ports.custody, key.ok, f"{signature.ok.header_line}\n{block}"
    )
    assert isinstance(checked, Error)
    assert checked.error.exit_code == 5


@pytest.mark.parametrize("label", ["test", " holdout ", "TEST"])
def test_harvest_refuses_holdout_before_scrubbing(label: str) -> None:
    ports = make_fake_runtime_deps()
    deps = AdapterRuntimeDeps(
        ports.subprocess,
        ports.fs,
        ports.keyring,
        ports.custody,
        ports.clock,
        ports.scrubber,
    )
    key = ports.custody.mint_campaign_key(parse_campaign_id("skillopt-test"))
    assert isinstance(key, Ok)
    result = harvest_rows(
        deps, key.ok, (TrajectoryRow(task_id="sample", split=label, text="hold"),)
    )
    assert isinstance(result, Error)
    assert result.error.reason_code == "holdout_quarantined"
    assert ports.scrubber.redacted_count == 0
