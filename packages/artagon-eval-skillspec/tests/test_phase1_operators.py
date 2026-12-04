"""Offline unit and property tests for SkillSpec Phase-1 operators, policy guards, and contracts."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Final

import pytest
from expression import NOTHING, Error, Ok, Some
from hypothesis import assume, given, strategies as st
from pydantic import ValidationError

from artagon_eval_core.domain.errors import EvalResult, QuotaCensoredError
from artagon_eval_core.domain.primitives import MODEL_SENTINELS, static_redacted_literal
from artagon_eval_core.plugins.contracts import QuarantinedOptimizerCorpus, QuarantinedTaskItem
from artagon_eval_core.runtime.curation import CurationBatch
from artagon_eval_core.runtime.proposer import ProposalRequest, ProposalResult
from artagon_eval_skillspec._common import sha256_text
from artagon_eval_skillspec.phase1_models import (
    PHASE1_INTENTS,
    IntentScore,
    MutationRequest,
    OfflinePlumbingScorer,
    Phase1Intent,
    Phase1SearchConfig,
    RepeatScore,
    RepeatScoreRequest,
)
from artagon_eval_skillspec.phase1_operators import (
    DeterministicIntentMutator,
    ProposerIntentMutator,
    apply_default_operator,
    frontmatter_block,
    merge_proposal,
    normalize_model,
    validate_candidate,
)
from artagon_eval_skillspec.phase1_policy import (
    bounded_gain,
    check_corpus_quarantine,
    check_sandbox_policy,
    select_winner,
)

if TYPE_CHECKING:
    from conftest import Support

_HEADINGS: Final[dict[str, str]] = {
    "clarify_triggers": "## Clarify Triggers",
    "tighten_boundaries": "## Tighten Boundaries",
    "ground_procedures": "## Ground Procedures",
    "harden_edge_cases": "## Harden Edge Cases",
}
_SEED_LINE_LIMIT: Final = 10_000_000
_SAFE_SEED = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters="\x00"),
    min_size=1,
).filter(lambda s: s.strip())
_GAIN = st.integers(min_value=-3, max_value=5)
_GAIN_TRIPLE = st.tuples(_GAIN, _GAIN, _GAIN)


def _assert_eval_error(result: object, *, kind: str, exit_code: int, reason: str) -> None:
    assert isinstance(result, Error)
    assert result.error.kind == kind
    assert result.error.exit_code == exit_code
    assert result.error.reason_code == reason


def _score(intent: str, gains: tuple[int, ...], status: str = "scored") -> IntentScore:
    return IntentScore(intent=intent, status=status, repeat_gains=gains)


# A. Canonical intent order


def test_phase1_intents_are_canonical_order() -> None:
    assert PHASE1_INTENTS == (
        "clarify_triggers",
        "tighten_boundaries",
        "ground_procedures",
        "harden_edge_cases",
    )


# B. Default operator output shape


@pytest.mark.parametrize("intent", PHASE1_INTENTS)
def test_default_operator_output_shape(support: Support, intent: Phase1Intent) -> None:
    seed = support.seed_skill_md
    output = apply_default_operator(seed, intent)
    heading = _HEADINGS[intent]
    lines = output.splitlines()
    words = intent.replace("_", " ")

    assert output.startswith(seed.rstrip())
    assert heading in lines
    assert f"Enforce {words} constraints." in output
    assert output.endswith("\n")
    after_heading = lines[lines.index(heading) + 1 :]
    assert len([line for line in after_heading if line.startswith("- ")]) == 2
    assert frontmatter_block(output) == frontmatter_block(seed)
    assert apply_default_operator(seed, intent) == output


def test_default_operator_outputs_are_pairwise_distinct(support: Support) -> None:
    outputs = {apply_default_operator(support.seed_skill_md, i) for i in PHASE1_INTENTS}
    assert len(outputs) == len(PHASE1_INTENTS)


# C. Default operator properties


@pytest.mark.property
@given(seed=st.text(), intent=st.sampled_from(PHASE1_INTENTS))
def test_default_operator_is_idempotent(seed: str, intent: Phase1Intent) -> None:
    once = apply_default_operator(seed, intent)
    assert apply_default_operator(once, intent) == once


@pytest.mark.property
@given(seed=st.text(), intent=st.sampled_from(PHASE1_INTENTS))
def test_default_operator_result_contains_heading(seed: str, intent: Phase1Intent) -> None:
    result = apply_default_operator(seed, intent)
    assert _HEADINGS[intent] in result.splitlines()


@pytest.mark.property
@given(seed=st.text(), intent=st.sampled_from(PHASE1_INTENTS))
def test_default_operator_keeps_seed_prefix(seed: str, intent: Phase1Intent) -> None:
    assume(_HEADINGS[intent] not in seed.splitlines())
    assert apply_default_operator(seed, intent).startswith(seed.rstrip())


# D. Default operator candidates pass validation


@pytest.mark.property
@given(seed=_SAFE_SEED, intent=st.sampled_from(PHASE1_INTENTS))
def test_default_operator_candidate_is_scored(seed: str, intent: Phase1Intent) -> None:
    assume(_HEADINGS[intent] not in seed.splitlines())
    candidate = apply_default_operator(seed, intent)
    assert validate_candidate(seed, candidate, _SEED_LINE_LIMIT) == "scored"


# E. validate_candidate


def test_validate_candidate_rejects_unchanged(support: Support) -> None:
    seed = support.seed_skill_md
    assert validate_candidate(seed, seed, _SEED_LINE_LIMIT) == "rejected_unchanged"


@pytest.mark.parametrize("candidate", ["", "   \n"])
def test_validate_candidate_rejects_blank(support: Support, candidate: str) -> None:
    assert validate_candidate(support.seed_skill_md, candidate, _SEED_LINE_LIMIT) == (
        "rejected_invalid"
    )


def test_validate_candidate_rejects_nul(support: Support) -> None:
    seed = support.seed_skill_md
    assert validate_candidate(seed, seed + "\0", _SEED_LINE_LIMIT) == "rejected_invalid"


def test_validate_candidate_counts_utf8_bytes() -> None:
    candidate = "é" * 10
    assert len(candidate.encode("utf-8")) == 20
    assert validate_candidate("x", candidate, 19) == "rejected_invalid"
    assert validate_candidate("x", candidate, 20) == "scored"


def test_validate_candidate_rejects_lone_surrogate() -> None:
    assert validate_candidate("x", "\ud800", _SEED_LINE_LIMIT) == "rejected_invalid"


def test_validate_candidate_rejects_changed_frontmatter() -> None:
    seed = "---\nname: demo\n---\nbody\n"
    candidate = "---\nname: other\n---\nbody\n"
    assert validate_candidate(seed, candidate, _SEED_LINE_LIMIT) == "rejected_invalid"


def test_validate_candidate_rejects_removed_frontmatter() -> None:
    seed = "---\nname: demo\n---\nbody\n"
    assert validate_candidate(seed, "body\n", _SEED_LINE_LIMIT) == "rejected_invalid"


def test_validate_candidate_rejects_added_frontmatter() -> None:
    candidate = "---\nname: demo\n---\nbody\n"
    assert validate_candidate("body\n", candidate, _SEED_LINE_LIMIT) == "rejected_invalid"


def test_validate_candidate_scores_body_change_with_same_frontmatter() -> None:
    seed = "---\nname: demo\n---\nbody\n"
    candidate = "---\nname: demo\n---\nnew body\n"
    assert validate_candidate(seed, candidate, _SEED_LINE_LIMIT) == "scored"


# F. frontmatter_block


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("# Title\nbody", ""),
        ("---\nname: x\n---\nbody", "---\nname: x\n---\n"),
        ("---\nname: x\n", ""),
        ("---\n---\nbody", "---\n---\n"),
        ("----\nname: x\n---\nbody", ""),
    ],
)
def test_frontmatter_block(text: str, expected: str) -> None:
    assert frontmatter_block(text) == expected


# G. merge_proposal


def test_merge_proposal_frontmatter_replaces_document(support: Support) -> None:
    proposal = "---\nname: new\n---\nbody\n"
    result = merge_proposal(support.seed_skill_md, "clarify_triggers", proposal)
    assert result == proposal


@pytest.mark.parametrize("proposal", ["", "  \n\t"])
def test_merge_proposal_blank_returns_seed(support: Support, proposal: str) -> None:
    assert merge_proposal(support.seed_skill_md, "clarify_triggers", proposal) == (
        support.seed_skill_md
    )


def test_merge_proposal_appends_under_intent_heading(support: Support) -> None:
    seed = support.seed_skill_md
    result = merge_proposal(seed, "ground_procedures", "Use the checklist.")
    assert result.startswith(seed.rstrip())
    assert _HEADINGS["ground_procedures"] in result.splitlines()
    assert "Use the checklist." in result


# H. normalize_model


def test_normalize_model_nothing_stays_nothing() -> None:
    assert normalize_model(NOTHING).is_none()


def test_normalize_model_keeps_concrete_id() -> None:
    assert normalize_model(Some("claude-x")) == Some("claude-x")


def test_normalize_model_strips_surrounding_whitespace() -> None:
    assert normalize_model(Some("  claude-x  ")) == Some("claude-x")


@pytest.mark.property
@given(
    sentinel=st.sampled_from(sorted(MODEL_SENTINELS)),
    flags=st.lists(st.booleans(), min_size=7, max_size=7),
    lead=st.text(alphabet=" \t\n", max_size=3),
    trail=st.text(alphabet=" \t\n", max_size=3),
)
def test_normalize_model_maps_sentinels_to_nothing(
    sentinel: str, flags: list[bool], lead: str, trail: str
) -> None:
    cased = "".join(
        ch.upper() if flag else ch.lower() for ch, flag in zip(sentinel, flags, strict=False)
    )
    assert normalize_model(Some(lead + cased + trail)).is_none()


@pytest.mark.property
@given(
    value=st.text(min_size=1).filter(
        lambda s: s.strip() and s.strip().lower() not in MODEL_SENTINELS
    )
)
def test_normalize_model_strips_concrete_values(value: str) -> None:
    assert normalize_model(Some(value)) == Some(value.strip())


# I. DeterministicIntentMutator


def test_deterministic_mutator_has_zero_launch_cost() -> None:
    assert DeterministicIntentMutator().launch_cost == 0


@pytest.mark.parametrize("intent", PHASE1_INTENTS)
def test_deterministic_mutator_matches_default_operator(
    support: Support, intent: Phase1Intent
) -> None:
    seed = support.seed_skill_md
    request = MutationRequest(intent=intent, seed_skill_md=seed, skill_id="demo", seed=0)
    result = DeterministicIntentMutator().mutate(request)
    assert isinstance(result, Ok)
    assert result.ok == apply_default_operator(seed, intent)


# J. ProposerIntentMutator


class _RecordingProposer:
    """Fake `ProposerPort` that records each request and returns a fixed reply."""

    def __init__(self, reply: EvalResult[ProposalResult]) -> None:
        self.reply = reply
        self.requests: list[ProposalRequest] = []

    def propose(self, request: ProposalRequest) -> EvalResult[ProposalResult]:
        self.requests.append(request)
        return self.reply


def test_proposer_mutator_launch_cost_and_instruction(support: Support) -> None:
    seed = support.seed_skill_md
    proposer = _RecordingProposer(Ok(ProposalResult(candidate="Use the checklist.")))
    mutator = ProposerIntentMutator(proposer=proposer, reflection=CurationBatch(rows=()))
    assert mutator.launch_cost == 1

    mutator.mutate(
        MutationRequest(intent="clarify_triggers", seed_skill_md=seed, skill_id="demo", seed=0)
    )

    assert len(proposer.requests) == 1
    instruction = proposer.requests[0].instruction
    # ProposalRequest.instruction is NonEmptyStr (strip_whitespace=True), so edge whitespace drops.
    assert seed.strip() in instruction
    assert "clarify triggers" in instruction


def test_proposer_mutator_merges_candidate(support: Support) -> None:
    seed = support.seed_skill_md
    proposer = _RecordingProposer(Ok(ProposalResult(candidate="Use the checklist.")))
    mutator = ProposerIntentMutator(proposer=proposer, reflection=CurationBatch(rows=()))

    result = mutator.mutate(
        MutationRequest(intent="clarify_triggers", seed_skill_md=seed, skill_id="demo", seed=0)
    )

    assert isinstance(result, Ok)
    assert result.ok == merge_proposal(seed, "clarify_triggers", "Use the checklist.")


def test_proposer_mutator_propagates_error(support: Support) -> None:
    error = QuotaCensoredError(reason_code="x", message=static_redacted_literal("x"))
    proposer = _RecordingProposer(Error(error))
    mutator = ProposerIntentMutator(proposer=proposer, reflection=CurationBatch(rows=()))

    result = mutator.mutate(
        MutationRequest(
            intent="clarify_triggers", seed_skill_md=support.seed_skill_md, skill_id="demo", seed=0
        )
    )

    assert isinstance(result, Error)
    assert result.error == error


# K. select_winner


def test_select_winner_picks_only_eligible_score() -> None:
    scores = (
        _score("clarify_triggers", (0, 0, 0)),
        _score("tighten_boundaries", (0, 0, 0)),
        _score("ground_procedures", (1, 1, 1)),
        _score("harden_edge_cases", (0, 0, 0)),
    )
    assert select_winner(scores, repeats=3, min_pooled_gain=3) == Some(scores[2])


def test_select_winner_rejects_any_negative_repeat() -> None:
    scores = (_score("clarify_triggers", (5, 5, -1)),)
    assert select_winner(scores, repeats=3, min_pooled_gain=3).is_none()


def test_select_winner_rejects_pooled_below_threshold() -> None:
    scores = (_score("clarify_triggers", (1, 1, 0)),)
    assert select_winner(scores, repeats=3, min_pooled_gain=3).is_none()


def test_select_winner_tie_keeps_earlier_score() -> None:
    scores = (
        _score("clarify_triggers", (1, 1, 1)),
        _score("tighten_boundaries", (1, 1, 1)),
    )
    assert select_winner(scores, repeats=3, min_pooled_gain=3) == Some(scores[0])


def test_select_winner_rejects_wrong_repeat_count() -> None:
    scores = (_score("clarify_triggers", (5, 5)),)
    assert select_winner(scores, repeats=3, min_pooled_gain=3).is_none()


@pytest.mark.parametrize("status", ["rejected_unchanged", "rejected_invalid"])
def test_select_winner_rejects_non_scored_status(status: str) -> None:
    scores = (_score("clarify_triggers", (1, 1, 1), status=status),)
    assert select_winner(scores, repeats=3, min_pooled_gain=3).is_none()


def test_select_winner_returns_nothing_without_eligible_score() -> None:
    assert select_winner((), repeats=3, min_pooled_gain=3).is_none()


@pytest.mark.property
@given(gains=st.tuples(_GAIN_TRIPLE, _GAIN_TRIPLE, _GAIN_TRIPLE, _GAIN_TRIPLE))
def test_select_winner_properties(gains: tuple[tuple[int, int, int], ...]) -> None:
    scores = tuple(_score(intent, gain) for intent, gain in zip(PHASE1_INTENTS, gains, strict=True))
    eligible = [
        s for s in scores if all(gain >= 0 for gain in s.repeat_gains) and sum(s.repeat_gains) >= 3
    ]
    winner = select_winner(scores, repeats=3, min_pooled_gain=3)
    match winner:
        case Some(chosen):
            assert chosen in eligible
            pooled = sum(chosen.repeat_gains)
            assert all(gain >= 0 for gain in chosen.repeat_gains)
            assert pooled >= 3
            assert pooled == max(sum(s.repeat_gains) for s in eligible)
            earlier = scores[: scores.index(chosen)]
            assert not any(s in eligible and sum(s.repeat_gains) == pooled for s in earlier)
        case _:
            assert eligible == []


# L. check_corpus_quarantine


def test_quarantine_accepts_clean_corpus(support: Support) -> None:
    result = check_corpus_quarantine(support.corpus())
    assert isinstance(result, Ok)
    assert result.ok is None


def test_quarantine_rejects_mislabeled_train_row(support: Support) -> None:
    corpus = QuarantinedOptimizerCorpus(
        skill_id="demo",
        train_tasks=(support.task("x-1", "val"),),
        val_tasks=support.corpus().val_tasks,
        test_quarantined_count=3,
        test_digest_sha256=support.test_digest,
    )
    _assert_eval_error(
        check_corpus_quarantine(corpus),
        kind="split_data",
        exit_code=65,
        reason="split_label_mismatch",
    )


def test_quarantine_rejects_shared_task_id(support: Support) -> None:
    val_item = QuarantinedTaskItem.model_validate(
        {
            "task_id": "train-0",
            "split": "val",
            "prompt": "prompt for val item",
            "expected_output": "expected for val item",
            "expectations": ("expectation for val item",),
            "content_sha256": hashlib.sha256(b"unrelated").hexdigest(),
        }
    )
    corpus = QuarantinedOptimizerCorpus(
        skill_id="demo",
        train_tasks=(support.task("train-0", "train"),),
        val_tasks=(val_item,),
        test_quarantined_count=3,
        test_digest_sha256=support.test_digest,
    )
    _assert_eval_error(
        check_corpus_quarantine(corpus),
        kind="split_data",
        exit_code=65,
        reason="cross_split_collision",
    )


def test_quarantine_rejects_shared_content_digest(support: Support) -> None:
    train_item = support.task("train-0", "train")
    val_item = QuarantinedTaskItem.model_validate(
        {
            "task_id": "val-x",
            "split": "val",
            "prompt": "prompt for val item",
            "expected_output": "expected for val item",
            "expectations": ("expectation for val item",),
            "content_sha256": train_item.content_sha256,
        }
    )
    corpus = QuarantinedOptimizerCorpus(
        skill_id="demo",
        train_tasks=(train_item,),
        val_tasks=(val_item,),
        test_quarantined_count=3,
        test_digest_sha256=support.test_digest,
    )
    _assert_eval_error(
        check_corpus_quarantine(corpus),
        kind="split_data",
        exit_code=65,
        reason="cross_split_collision",
    )


# M. check_sandbox_policy truth table


@pytest.mark.parametrize(
    ("sandbox_active", "allow_unsandboxed"),
    [(True, True), (True, False), (False, True), (False, False)],
)
def test_sandbox_policy_truth_table(
    support: Support, sandbox_active: bool, allow_unsandboxed: bool
) -> None:
    request = support.optimizer_request(
        os_sandbox_active=sandbox_active,
        allow_unsandboxed_candidates=allow_unsandboxed,
    )
    result = check_sandbox_policy(request)
    if sandbox_active or allow_unsandboxed:
        assert isinstance(result, Ok)
        assert result.ok is None
    else:
        _assert_eval_error(
            result,
            kind="isolation_tamper",
            exit_code=5,
            reason="unsandboxed_candidates_disallowed",
        )


# N. bounded_gain


@pytest.mark.property
@given(gain=st.integers(min_value=-50, max_value=50))
def test_bounded_gain_limits_to_task_count(support: Support, gain: int) -> None:
    corpus = support.corpus()
    result = bounded_gain(corpus, RepeatScore(net_gain=gain))
    if abs(gain) <= 4:
        assert isinstance(result, Ok)
        assert result.ok == gain
    else:
        _assert_eval_error(
            result,
            kind="schema_usage",
            exit_code=2,
            reason="repeat_gain_out_of_range",
        )


# O. Strict rejection and immutability


def test_repeat_score_rejects_extra_test_executions() -> None:
    with pytest.raises(ValidationError):
        RepeatScore.model_validate({"net_gain": 1, "test_executions": 1})


def test_repeat_score_rejects_bool_as_int() -> None:
    with pytest.raises(ValidationError):
        RepeatScore.model_validate({"net_gain": True})


def test_repeat_score_rejects_unknown_key() -> None:
    with pytest.raises(ValidationError):
        RepeatScore.model_validate({"net_gain": 1, "extra": 1})


def test_search_config_is_immutable() -> None:
    config = Phase1SearchConfig()
    with pytest.raises(ValidationError):
        config.repeats = 5


def test_search_config_rejects_zero_repeats() -> None:
    with pytest.raises(ValidationError):
        Phase1SearchConfig.model_validate({"repeats": 0})


def test_mutation_request_rejects_unknown_intent() -> None:
    with pytest.raises(ValidationError):
        MutationRequest.model_validate(
            {
                "intent": "rewrite_everything",
                "seed_skill_md": "x",
                "skill_id": "demo",
                "seed": 0,
            }
        )


def test_quarantined_task_item_rejects_test_split() -> None:
    with pytest.raises(ValidationError):
        QuarantinedTaskItem.model_validate(
            {
                "task_id": "t-1",
                "split": "test",
                "prompt": "p",
                "expected_output": "e",
                "expectations": ("x",),
                "content_sha256": "0" * 64,
            }
        )


# P. OfflinePlumbingScorer


def _repeat_request(support: Support, candidate: str) -> RepeatScoreRequest:
    corpus = support.corpus()
    return RepeatScoreRequest(
        intent="clarify_triggers",
        repeat_index=0,
        seed_skill_md="a",
        candidate_skill_md=candidate,
        skill_id="demo",
        harness="claude",
        seed=0,
        train_tasks=corpus.train_tasks,
        val_tasks=corpus.val_tasks,
    )


def test_offline_scorer_gains_one_for_non_blank_candidate(support: Support) -> None:
    _, deps = support.ports()
    result = OfflinePlumbingScorer().score_repeat(_repeat_request(support, "b"), deps)
    assert isinstance(result, Ok)
    assert result.ok == RepeatScore(net_gain=1)


def test_offline_scorer_gains_zero_for_blank_candidate(support: Support) -> None:
    _, deps = support.ports()
    result = OfflinePlumbingScorer().score_repeat(_repeat_request(support, "  "), deps)
    assert isinstance(result, Ok)
    assert result.ok == RepeatScore(net_gain=0)


# Q. sha256_text


@pytest.mark.property
@given(text=st.text(alphabet=st.characters(blacklist_categories=("Cs",))))
def test_sha256_text_matches_hashlib(text: str) -> None:
    assert sha256_text(text) == hashlib.sha256(text.encode("utf-8")).hexdigest()
