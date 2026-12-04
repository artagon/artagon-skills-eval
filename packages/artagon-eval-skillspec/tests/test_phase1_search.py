"""Offline tests for SkillSpec Phase-1 search: operators, guards, staging, and adapter wiring."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

import pytest
from expression import NOTHING, Error, Ok, Some
from hypothesis import assume, given, strategies as st
from pydantic import ValidationError

from artagon_eval_core.domain.errors import EvalError, EvalResult
from artagon_eval_core.plugins.contracts import OptimizerReceipt
from artagon_eval_core.ports.fakes import FakePortsBundle
from artagon_eval_core.runtime.latch import CampaignAbortLatch
from artagon_eval_skillspec.phase1_models import (
    PHASE1_INTENTS,
    IntentMutatorPort,
    MutationRequest,
    Phase1Intent,
    Phase1SearchOutcome,
)
from artagon_eval_skillspec.phase1_operators import (
    DeterministicIntentMutator,
    apply_default_operator,
)
from artagon_eval_skillspec.phase1_search import Phase1Runtime, run_phase1_search
from artagon_eval_skillspec.plugin import SkillSpecOptimizerAdapter

if TYPE_CHECKING:
    from conftest import ScriptedScorer, Support

CANONICAL: Final[tuple[Phase1Intent, ...]] = (
    "clarify_triggers",
    "tighten_boundaries",
    "ground_procedures",
    "harden_edge_cases",
)
HEADINGS: Final[Mapping[str, str]] = {
    "clarify_triggers": "## Clarify Triggers",
    "tighten_boundaries": "## Tighten Boundaries",
    "ground_procedures": "## Ground Procedures",
    "harden_edge_cases": "## Harden Edge Cases",
}
WINNER: Final[Phase1Intent] = "ground_procedures"
PATCH_HEADER: Final = "diff --git a/skills/demo/SKILL.md b/skills/demo/SKILL.md"
OTHER_ADAPTERS: Final = ("dspy-gepa", "optimize-anything", "pydsp", "skillopt", "evoskill")
TASK_TEXT: Final = ("prompt for train-0", "expected for val-1")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _text(data: bytes) -> str:
    return data.decode("utf-8")


def _winning_gains(intent: Phase1Intent = WINNER) -> dict[str, tuple[int, ...]]:
    return {intent: (1, 1, 1)}


def _ok[T](result: EvalResult[T]) -> T:
    assert isinstance(result, Ok), f"expected Ok, got {result!r}"
    return result.ok


def _err[T](result: EvalResult[T]) -> EvalError:
    assert isinstance(result, Error), f"expected Error, got {result!r}"
    return result.error


def _run_file(support: Support, name: str) -> Path:
    return support.run_dir().path / name


def _files_under(bundle: FakePortsBundle, root: Path) -> dict[Path, bytes]:
    return {path: data for path, data in bundle.fs.files.items() if path.is_relative_to(root)}


@dataclass(frozen=True, slots=True)
class _Run:
    bundle: FakePortsBundle
    scorer: ScriptedScorer
    latch: CampaignAbortLatch
    before: dict[Path, bytes]
    result: EvalResult[Phase1SearchOutcome]


def _run(
    support: Support,
    *,
    gains: Mapping[str, tuple[int, ...]] | None = None,
    install: bool = True,
    seed_text: str | None = None,
    setup: Callable[[FakePortsBundle], None] | None = None,
    ambient_env: Callable[[], Mapping[str, str]] | None = None,
    mutator: IntentMutatorPort | None = None,
    fail_at_call: int | None = None,
    **overrides: object,
) -> _Run:
    """Arrange fresh fake ports, run Phase 1 once, and snapshot the fake fs before the run."""
    bundle, deps = support.ports()
    if install:
        _ = support.install_skill(bundle, text=seed_text)
    if setup is not None:
        setup(bundle)
    scorer = support.scorer(_winning_gains() if gains is None else gains, fail_at_call=fail_at_call)
    latch = CampaignAbortLatch()
    runtime = Phase1Runtime(
        scorer=scorer,
        mutator=DeterministicIntentMutator() if mutator is None else mutator,
        ambient_env=support.clean_env if ambient_env is None else ambient_env,
        latch=latch,
    )
    before = dict(bundle.fs.files)
    result = run_phase1_search(support.optimizer_request(**overrides), deps, runtime)
    return _Run(bundle=bundle, scorer=scorer, latch=latch, before=before, result=result)


# A. Operators and staged patch


@pytest.mark.parametrize("intent", CANONICAL)
def test_winning_operator_stages_unapplied_patch(support: Support, intent: Phase1Intent) -> None:
    run = _run(support, gains=_winning_gains(intent))
    outcome = _ok(run.result)
    receipt = outcome.receipt
    seed = support.seed_skill_md
    candidate = apply_default_operator(seed, intent)

    assert receipt.adapter_name == "skillspec"
    assert receipt.promotion_status == "unpromoted_candidate"
    assert outcome.winning_intent == Some(intent)
    assert outcome.pooled_net_gain == 3
    assert receipt.test_executions == 0
    assert receipt.seed_sha256 == _sha(seed.encode("utf-8"))
    assert receipt.candidate_sha256 == Some(_sha(candidate.encode("utf-8")))
    assert receipt.candidate_patch_rel == Some("scratch/skill-eval/run-1/candidate.patch")
    assert receipt.launches_used == 12
    assert receipt.train_count == 2
    assert receipt.val_count == 2
    assert receipt.test_quarantined_count == 3
    assert receipt.max_cli_launches == 20
    assert receipt.os_sandbox_active is True

    patch = _text(run.bundle.fs.files[_run_file(support, "candidate.patch")])
    lines = patch.splitlines()
    assert patch.startswith(PATCH_HEADER)
    assert f"+{HEADINGS[intent]}" in lines
    removed = [line for line in lines if line.startswith("-") and not line.startswith("--- a/")]
    assert removed == []


# B. Every operator is searched


def test_every_operator_is_searched_in_canonical_order(support: Support) -> None:
    assert PHASE1_INTENTS == CANONICAL
    run = _run(support)
    outcome = _ok(run.result)

    assert [request.intent for request in run.scorer.requests] == [
        intent for intent in CANONICAL for _ in range(3)
    ]
    assert [request.repeat_index for request in run.scorer.requests] == [0, 1, 2] * 4
    assert tuple(score.intent for score in outcome.scores) == CANONICAL
    assert all(score.status == "scored" for score in outcome.scores)


# C. Holdout quarantine


def test_scorer_requests_use_only_train_and_val_tasks(support: Support) -> None:
    run = _run(support)
    _ = _ok(run.result)

    assert run.scorer.requests
    for request in run.scorer.requests:
        assert all(task.split == "train" for task in request.train_tasks)
        assert all(task.split == "val" for task in request.val_tasks)
        assert request.test_executions == 0
        assert support.test_digest not in request.model_dump_json()


def test_holdout_digest_and_task_text_stay_out_of_artifacts(support: Support) -> None:
    run = _run(support)
    outcome = _ok(run.result)
    patch = run.bundle.fs.files[_run_file(support, "candidate.patch")]
    report = run.bundle.fs.files[_run_file(support, "phase1-search.json")]
    blobs = (
        patch,
        report,
        outcome.receipt.model_dump_json().encode("utf-8"),
        outcome.model_dump_json().encode("utf-8"),
    )
    for blob in blobs:
        assert support.test_digest.encode("ascii") not in blob
        for text in TASK_TEXT:
            assert text.encode("utf-8") not in blob


def test_receipt_rejects_nonzero_test_executions(support: Support) -> None:
    receipt = _ok(_run(support).result).receipt
    payload = {**receipt.model_dump(), "test_executions": 1}
    with pytest.raises(ValidationError, match="test_executions"):
        _ = OptimizerReceipt.model_validate(payload)


_gain = st.integers(min_value=-2, max_value=3)
_gain_triple = st.tuples(_gain, _gain, _gain)


@pytest.mark.property
@given(
    clarify=_gain_triple,
    tighten=_gain_triple,
    ground=_gain_triple,
    harden=_gain_triple,
)
def test_random_gains_never_touch_the_test_split(
    support: Support,
    clarify: tuple[int, ...],
    tighten: tuple[int, ...],
    ground: tuple[int, ...],
    harden: tuple[int, ...],
) -> None:
    gains = {
        "clarify_triggers": clarify,
        "tighten_boundaries": tighten,
        "ground_procedures": ground,
        "harden_edge_cases": harden,
    }
    run = _run(support, gains=gains)
    outcome = _ok(run.result)

    assert outcome.receipt.test_executions == 0
    assert all(request.test_executions == 0 for request in run.scorer.requests)
    digest = support.test_digest.encode("ascii")
    files = _files_under(run.bundle, support.run_dir().path)
    assert all(digest not in data for data in files.values())


# D. Sandbox fail-closed


def test_unsandboxed_search_is_refused_by_default(support: Support) -> None:
    run = _run(support, os_sandbox_active=False)
    error = _err(run.result)

    assert error.kind == "isolation_tamper"
    assert error.exit_code == 5
    assert error.reason_code == "unsandboxed_candidates_disallowed"
    assert run.scorer.requests == []
    assert run.bundle.fs.files == run.before


def test_sandbox_check_runs_before_seed_read(support: Support) -> None:
    run = _run(support, install=False, os_sandbox_active=False)
    error = _err(run.result)

    assert error.kind == "isolation_tamper"
    assert error.reason_code == "unsandboxed_candidates_disallowed"
    assert run.scorer.requests == []


def test_explicit_opt_in_allows_unsandboxed_search(support: Support) -> None:
    run = _run(support, os_sandbox_active=False, allow_unsandboxed_candidates=True)
    receipt = _ok(run.result).receipt

    assert receipt.os_sandbox_active is False
    assert receipt.promotion_status == "unpromoted_candidate"


# E. Billing-env refusal


def test_metered_billing_env_is_refused(support: Support) -> None:
    def metered_env() -> dict[str, str]:
        return {**support.clean_env(), "ANTHROPIC_API_KEY": "sk-live-VALUE"}

    run = _run(support, ambient_env=metered_env)
    error = _err(run.result)

    assert error.kind == "billing_guard"
    assert error.exit_code == 4
    assert error.reason_code == "subscription_forbids_metered_env"
    assert run.scorer.requests == []
    assert run.bundle.fs.files == run.before
    assert "sk-live-VALUE" not in error.model_dump_json()


# F. LaunchBudget exhaustion


def test_launch_budget_exhaustion_stops_the_search(support: Support) -> None:
    run = _run(support, max_cli_launches=5)
    error = _err(run.result)

    assert error.kind == "billing_guard"
    assert error.reason_code == "launch_budget_exhausted"
    assert len(run.scorer.requests) == 5
    assert _files_under(run.bundle, support.run_dir().path) == {}
    assert run.latch.is_tripped is True


def test_launch_budget_boundary_is_exact(support: Support) -> None:
    exact = _ok(_run(support, max_cli_launches=12).result)
    assert exact.receipt.launches_used == 12

    short = _err(_run(support, max_cli_launches=11).result)
    assert short.reason_code == "launch_budget_exhausted"


# G. Mutator launch cost


class _CostedMutator:
    """Operator that charges one launch per mutation, using the default text edits."""

    @property
    def launch_cost(self) -> int:
        return 1

    def mutate(self, request: MutationRequest) -> EvalResult[str]:
        return Ok(apply_default_operator(request.seed_skill_md, request.intent))


def test_mutator_launch_cost_is_charged_per_operator(support: Support) -> None:
    mutator: IntentMutatorPort = _CostedMutator()
    outcome = _ok(_run(support, mutator=mutator).result)

    assert outcome.receipt.launches_used == 16


# H. Negative-repeat short-circuit


def test_negative_repeat_stops_that_operator_early(support: Support) -> None:
    run = _run(
        support,
        gains={"clarify_triggers": (-1, 1, 1), "ground_procedures": (1, 1, 1)},
    )
    outcome = _ok(run.result)

    assert outcome.scores[0].repeat_gains == (-1,)
    assert outcome.receipt.launches_used == 10
    assert outcome.winning_intent == Some("ground_procedures")
    assert sum(1 for request in run.scorer.requests if request.intent == "clarify_triggers") == 1


# I. No viable candidate


def test_no_viable_candidate_stages_no_patch(support: Support) -> None:
    run = _run(support, gains={})
    outcome = _ok(run.result)
    receipt = outcome.receipt

    assert receipt.promotion_status == "no_viable_candidate"
    assert receipt.candidate_sha256.is_none()
    assert receipt.candidate_patch_rel.is_none()
    assert outcome.winning_intent.is_none()
    assert _run_file(support, "candidate.patch") not in run.bundle.fs.files

    report = json.loads(run.bundle.fs.files[_run_file(support, "phase1-search.json")])
    assert report["promotion_status"] == "no_viable_candidate"
    assert report["test_executions"] == 0
    assert report["winning_intent"] is None


def test_pooled_gain_below_threshold_is_not_viable(support: Support) -> None:
    run = _run(support, gains={"clarify_triggers": (1, 1, 0)})
    outcome = _ok(run.result)

    assert outcome.receipt.promotion_status == "no_viable_candidate"
    assert outcome.winning_intent.is_none()
    assert _run_file(support, "candidate.patch") not in run.bundle.fs.files


# J. Tie-break and pooled ranking


def test_tie_keeps_earlier_canonical_operator(support: Support) -> None:
    run = _run(
        support,
        gains={"clarify_triggers": (1, 1, 1), "harden_edge_cases": (1, 1, 1)},
    )
    assert _ok(run.result).winning_intent == Some("clarify_triggers")


def test_higher_pooled_gain_wins(support: Support) -> None:
    run = _run(
        support,
        gains={"clarify_triggers": (1, 1, 1), "harden_edge_cases": (2, 2, 2)},
    )
    outcome = _ok(run.result)

    assert outcome.winning_intent == Some("harden_edge_cases")
    assert outcome.pooled_net_gain == 6


# K. Confinement and no source mutation


def test_only_two_new_files_are_written_inside_run_dir(support: Support) -> None:
    run = _run(support)
    _ = _ok(run.result)
    run_dir = support.run_dir().path
    new_keys = set(run.bundle.fs.files) - set(run.before)

    assert new_keys == {run_dir / "candidate.patch", run_dir / "phase1-search.json"}
    assert all(path.is_relative_to(run_dir) for path in new_keys)
    assert all(run.bundle.fs.files[path] == data for path, data in run.before.items())
    seed_path = support.repo_root / support.skill_rel / "SKILL.md"
    assert run.bundle.fs.files[seed_path] == support.seed_skill_md.encode("utf-8")


_skill_body = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters="\x00"),
    max_size=200,
).filter(lambda body: body.strip() != "")


@pytest.mark.property
@given(body=_skill_body)
def test_random_seed_bodies_only_add_two_run_files(support: Support, body: str) -> None:
    seed_text = support.seed_skill_md + body
    # A body that already holds an operator heading makes that operator unchanged.
    assume(not any(heading in seed_text.splitlines() for heading in HEADINGS.values()))
    run = _run(support, seed_text=seed_text)
    outcome = _ok(run.result)
    run_dir = support.run_dir().path
    new_keys = set(run.bundle.fs.files) - set(run.before)

    assert new_keys == {run_dir / "candidate.patch", run_dir / "phase1-search.json"}
    assert all(run.bundle.fs.files[path] == data for path, data in run.before.items())
    assert outcome.receipt.seed_sha256 == _sha(seed_text.encode("utf-8"))


# L. Patch target outside a skills tree


def test_patch_target_outside_skills_tree_is_refused(support: Support) -> None:
    def seed_under_docs(bundle: FakePortsBundle) -> None:
        path = support.repo_root / "docs/demo/SKILL.md"
        bundle.fs.files[path] = support.seed_skill_md.encode("utf-8")

    run = _run(support, install=False, setup=seed_under_docs, skill_rel_dir="docs/demo")
    error = _err(run.result)

    assert error.kind == "isolation_tamper"
    assert error.reason_code == "patch_confinement_failed"
    assert _files_under(run.bundle, support.run_dir().path) == {}


# M. Symlink hostility


def test_symlinked_seed_is_refused(support: Support) -> None:
    def link_seed(bundle: FakePortsBundle) -> None:
        bundle.fs.symlinks.add(support.repo_root / support.skill_rel / "SKILL.md")

    run = _run(support, setup=link_seed)
    error = _err(run.result)

    assert error.kind == "isolation_tamper"
    assert run.scorer.requests == []


def test_symlinked_run_dir_is_refused(support: Support) -> None:
    def link_run_dir(bundle: FakePortsBundle) -> None:
        bundle.fs.symlinks.add(support.run_dir().path)

    run = _run(support, setup=link_run_dir)
    error = _err(run.result)

    assert error.kind == "isolation_tamper"
    assert _files_under(run.bundle, support.run_dir().path) == {}


# N. Seed problems


def test_missing_seed_is_refused_before_any_launch(support: Support) -> None:
    run = _run(support, install=False)
    error = _err(run.result)

    assert error.kind == "isolation_tamper"
    assert run.scorer.requests == []


def test_whitespace_only_seed_is_schema_error(support: Support) -> None:
    run = _run(support, seed_text="  \n")
    error = _err(run.result)

    assert error.kind == "schema_usage"
    assert error.reason_code == "invalid_skill_md"
    assert run.scorer.requests == []


# O. Scorer failure


def test_scorer_failure_trips_latch_and_writes_nothing(support: Support) -> None:
    run = _run(support, fail_at_call=2)
    error = _err(run.result)

    assert error.kind == "quota_censored"
    assert error.reason_code == "scripted_scorer_failure"
    assert len(run.scorer.requests) == 2
    assert _files_under(run.bundle, support.run_dir().path) == {}
    assert run.latch.is_tripped is True


# P. Out-of-range gain


def test_out_of_range_gain_is_schema_error(support: Support) -> None:
    run = _run(support, gains={"clarify_triggers": (99, 0, 0)})
    error = _err(run.result)

    assert error.kind == "schema_usage"
    assert error.reason_code == "repeat_gain_out_of_range"


# Q. Unchanged candidate


def test_seed_with_operator_heading_is_rejected_unchanged(support: Support) -> None:
    seed_text = support.seed_skill_md + "\n## Clarify Triggers\n\nAlready here.\n"
    run = _run(support, seed_text=seed_text)
    outcome = _ok(run.result)
    clarify = outcome.scores[0]

    assert clarify.intent == "clarify_triggers"
    assert clarify.status == "rejected_unchanged"
    assert clarify.repeat_gains == ()
    assert all(request.intent != "clarify_triggers" for request in run.scorer.requests)
    assert outcome.receipt.launches_used == 9


# R. Model handling


def test_concrete_model_reaches_every_scorer_request(support: Support) -> None:
    run = _run(support)
    _ = _ok(run.result)

    assert run.scorer.requests
    assert all(request.model == Some("claude-test-model") for request in run.scorer.requests)


def test_absent_model_reaches_every_scorer_request_as_none(support: Support) -> None:
    run = _run(support, model=NOTHING)
    _ = _ok(run.result)
    assert run.scorer.requests
    assert all(request.model.is_none() for request in run.scorer.requests)


@pytest.mark.parametrize("sentinel", ["auto", "default"])
def test_model_sentinels_are_rejected_at_request_construction(
    support: Support, sentinel: str
) -> None:
    with pytest.raises(ValidationError):
        _ = support.optimizer_request(model=sentinel)


# S. Pre-tripped latch


def test_pre_tripped_latch_blocks_every_launch(support: Support) -> None:
    earlier_error = _err(_run(support, os_sandbox_active=False).result)
    latch = CampaignAbortLatch()
    latch.trip(earlier_error)

    bundle, deps = support.ports()
    _ = support.install_skill(bundle)
    scorer = support.scorer(_winning_gains())
    runtime = Phase1Runtime(scorer=scorer, ambient_env=support.clean_env, latch=latch)
    result = run_phase1_search(support.optimizer_request(), deps, runtime)

    assert _err(result).reason_code == earlier_error.reason_code
    assert scorer.requests == []
    assert _files_under(bundle, support.run_dir().path) == {}


# T. Plugin wiring


def test_adapter_without_scorer_is_unavailable(support: Support) -> None:
    _, deps = support.ports()
    error = _err(SkillSpecOptimizerAdapter().run_optimization(support.optimizer_request(), deps))

    assert error.kind == "adapter_unavailable"
    assert error.exit_code == 69
    assert error.reason_code == "skillspec_scorer_not_configured"


def test_adapter_with_scorer_returns_receipt(support: Support) -> None:
    bundle, deps = support.ports()
    _ = support.install_skill(bundle)
    scorer = support.scorer(_winning_gains())
    adapter = SkillSpecOptimizerAdapter(scorer=Some(scorer), ambient_env=support.clean_env)
    receipt = _ok(adapter.run_optimization(support.optimizer_request(), deps))

    assert isinstance(receipt, OptimizerReceipt)
    assert receipt.adapter_name == "skillspec"
    assert receipt.test_executions == 0
    assert receipt.promotion_status == "unpromoted_candidate"


@pytest.mark.parametrize("adapter_name", OTHER_ADAPTERS)
def test_adapter_rejects_other_optimizer_names(support: Support, adapter_name: str) -> None:
    bundle, deps = support.ports()
    _ = support.install_skill(bundle)
    scorer = support.scorer(_winning_gains())
    adapter = SkillSpecOptimizerAdapter(scorer=Some(scorer), ambient_env=support.clean_env)
    request = support.optimizer_request(adapter_name=adapter_name)
    error = _err(adapter.run_optimization(request, deps))

    assert error.kind == "schema_usage"
    assert error.reason_code == "unsupported_optimizer_adapter"
    assert scorer.requests == []


# U. Determinism


def test_two_identical_runs_produce_identical_artifacts(support: Support) -> None:
    first = _run(support)
    second = _run(support)

    assert _ok(first.result).receipt == _ok(second.result).receipt
    for name in ("candidate.patch", "phase1-search.json"):
        path = _run_file(support, name)
        assert first.bundle.fs.files[path] == second.bundle.fs.files[path]


# V. Report content


def test_report_mirrors_receipt(support: Support) -> None:
    run = _run(support)
    receipt = _ok(run.result).receipt
    report = json.loads(run.bundle.fs.files[_run_file(support, "phase1-search.json")])

    assert report["schema"] == "artagon-skillspec-phase1-search/v1"
    assert report["adapter_name"] == "skillspec"
    assert report["test_executions"] == 0
    assert report["winning_intent"] == WINNER
    assert len(report["intents"]) == 4
    assert [entry["intent"] for entry in report["intents"]] == list(CANONICAL)
    assert report["seed_sha256"] == receipt.seed_sha256
    assert report["candidate_sha256"] == receipt.candidate_sha256.default_value(None)
