"""Regression pins: token-exact subcommand matching and the campaign-fatal abort-latch policy."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from expression import Error, Ok
from hypothesis import given, strategies as st

from artagon_eval_core.plugins.contracts import QuarantinedOptimizerCorpus
from artagon_eval_core.runtime.latch import CampaignAbortLatch
from artagon_eval_skillspec.phase1_search import Phase1Runtime, run_phase1_search
from artagon_eval_skillspec.pin_manifest import parse_pin_manifest
from artagon_eval_skillspec.pin_runner import SkillSpecRuntime, run_pinned_benchmark
from artagon_eval_skillspec.pin_verify import authorize_command

if TYPE_CHECKING:
    from conftest import Support

ALLOWED = ("doctor", "boundary assess", "boundary check", "index", "route")


@pytest.mark.parametrize(
    "tokens",
    [
        ("boundary assess",),
        ("boundary assess", "skills/demo"),
        ("boundary check", "--against", "HEAD"),
        ("boundary", "assess skills/demo"),
        ("doctor skills/demo",),
        ("route\tdemo",),
    ],
)
def test_subcommand_words_must_be_separate_argv_tokens(
    support: Support, tokens: tuple[str, ...]
) -> None:
    manifest = parse_pin_manifest(support.pin_text()).ok
    result = authorize_command(manifest, tokens)
    assert isinstance(result, Error)
    assert result.error.kind == "isolation_tamper"
    assert result.error.reason_code == "skillspec_subcommand_unknown"


@pytest.mark.property
@given(
    key=st.sampled_from(ALLOWED),
    padding=st.text(alphabet=" \t\n", min_size=1, max_size=3),
    lead=st.booleans(),
)
def test_whitespace_padded_subcommand_token_is_never_authorized(
    support: Support, key: str, padding: str, lead: bool
) -> None:
    manifest = parse_pin_manifest(support.pin_text()).ok
    words = key.split(" ")
    words[0 if lead else -1] = f"{padding}{words[0]}" if lead else f"{words[-1]}{padding}"
    assert isinstance(authorize_command(manifest, (*words, "skills/demo")), Error)


@pytest.mark.property
@given(key=st.sampled_from(ALLOWED))
def test_token_exact_allowlist_entries_are_authorized(support: Support, key: str) -> None:
    manifest = parse_pin_manifest(support.pin_text()).ok
    tokens = (*key.split(" "), "skills/demo")
    assert authorize_command(manifest, tokens) == Ok(tokens)


def _benchmark_runtime(support: Support, latch: CampaignAbortLatch) -> SkillSpecRuntime:
    return SkillSpecRuntime(
        ambient_env=support.clean_env, platform_key=lambda: support.platform, latch=latch
    )


def test_benchmark_usage_error_does_not_trip_the_latch(support: Support) -> None:
    bundle, deps = support.ports()
    latch = CampaignAbortLatch()
    request = support.benchmark_request("validate")

    result = run_pinned_benchmark(request, request.params, deps, _benchmark_runtime(support, latch))

    assert isinstance(result, Error)
    assert result.error.kind == "schema_usage"  # The pin file is missing.
    assert latch.is_tripped is False
    assert bundle.subprocess.requests == []


def test_benchmark_missing_binary_does_not_trip_the_latch(support: Support) -> None:
    bundle, deps = support.ports()
    support.install_pin(bundle)
    latch = CampaignAbortLatch()
    request = support.benchmark_request("validate")

    result = run_pinned_benchmark(request, request.params, deps, _benchmark_runtime(support, latch))

    assert isinstance(result, Error)
    assert result.error.kind == "adapter_unavailable"
    assert latch.is_tripped is False


def test_benchmark_tamper_trips_the_latch_and_blocks_the_next_call(support: Support) -> None:
    bundle, deps = support.ports()
    support.install_pin(bundle)
    support.install_binary(bundle, data=b"tampered")
    latch = CampaignAbortLatch()
    request = support.benchmark_request("validate")
    runtime = _benchmark_runtime(support, latch)

    first = run_pinned_benchmark(request, request.params, deps, runtime)
    assert isinstance(first, Error)
    assert first.error.reason_code == "skillspec_binary_sha256_mismatch"
    assert latch.is_tripped is True

    # A repaired binary does not clear the latch: the campaign stays aborted.
    support.install_binary(bundle)
    second = run_pinned_benchmark(request, request.params, deps, runtime)
    assert isinstance(second, Error)
    assert second.error.reason_code == "skillspec_binary_sha256_mismatch"
    assert bundle.subprocess.requests == []


def test_shared_latch_trip_terminates_active_child_groups(support: Support) -> None:
    bundle, deps = support.ports()
    latch = CampaignAbortLatch()
    request = support.benchmark_request("validate")
    usage = run_pinned_benchmark(request, request.params, deps, _benchmark_runtime(support, latch))
    assert isinstance(usage, Error)
    assert latch.is_tripped is False

    bundle.subprocess.active_groups = 3
    latch.trip(usage.error)

    assert bundle.subprocess.active_groups == 0


def test_optimizer_usage_and_split_errors_do_not_trip_the_latch(support: Support) -> None:
    bundle, deps = support.ports()
    _ = support.install_skill(bundle, text="  \n")
    latch = CampaignAbortLatch()
    runtime = Phase1Runtime(scorer=support.scorer(), ambient_env=support.clean_env, latch=latch)

    usage = run_phase1_search(support.optimizer_request(), deps, runtime)
    assert isinstance(usage, Error)
    assert usage.error.reason_code == "invalid_skill_md"
    assert latch.is_tripped is False

    base = support.corpus()
    corpus = QuarantinedOptimizerCorpus(
        skill_id=base.skill_id,
        train_tasks=(support.task("x-1", "val"),),
        val_tasks=base.val_tasks,
        test_quarantined_count=base.test_quarantined_count,
        test_digest_sha256=base.test_digest_sha256,
    )
    split = run_phase1_search(support.optimizer_request(corpus=corpus), deps, runtime)
    assert isinstance(split, Error)
    assert split.error.kind == "split_data"
    assert latch.is_tripped is False


def test_optimizer_sandbox_refusal_trips_the_latch(support: Support) -> None:
    _, deps = support.ports()
    scorer = support.scorer()
    latch = CampaignAbortLatch()
    runtime = Phase1Runtime(scorer=scorer, ambient_env=support.clean_env, latch=latch)

    result = run_phase1_search(support.optimizer_request(os_sandbox_active=False), deps, runtime)

    assert isinstance(result, Error)
    assert result.error.reason_code == "unsandboxed_candidates_disallowed"
    assert latch.is_tripped is True
    assert scorer.requests == []
