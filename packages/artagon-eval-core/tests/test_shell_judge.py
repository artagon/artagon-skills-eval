"""Blind-judge prompt, leak canary, score parsing, and vendor-blind judge panel tests."""

from __future__ import annotations

import hashlib
import json
import re
import string
from pathlib import Path
from typing import get_args

import pytest
from expression import Error, Ok, Some
from hypothesis import assume, given, strategies as st

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.judge_policy import DEFAULT_VENDOR_BILLING_TOKENS
from artagon_eval_core.domain.primitives import VendorFamily
from artagon_eval_core.ports.effects import SubprocessResult
from artagon_eval_core.ports.fakes import FakeSubprocessPort
from artagon_eval_core.runtime.redact import SecretVault
from artagon_eval_core.shell.judge_blind import (
    BlindPrompt,
    JudgeCandidate,
    JudgeRequest,
    blind_code,
    build_blind_prompt,
    parse_judge_scores,
)
from artagon_eval_core.shell.judge_runner import (
    JudgeMemberVerdict,
    JudgePanelVerdict,
    JudgeSeat,
    run_judge_panel,
)

VENDOR_FAMILIES: tuple[VendorFamily, ...] = get_args(VendorFamily)
MODEL_NAMES: tuple[str, ...] = ("claude-opus-5-5", "gpt-6.2-sol", "gemini-4-neon-high")
CODE_RE = re.compile(r"CAND_[0-9a-f]{8}")
ARM_ID_STRATEGY = st.from_regex(r"arm-[a-z]{3,8}", fullmatch=True)
CWD = Path("judge-cwd")
# Synthetic eval temp root for blinding tests; the path is data and is never touched.
EVAL_TMP_ROOT = "/var/tmp/art-eval-501"  # noqa: S108
TASK = "Summarize the two answers."
RUBRIC = "Rate accuracy and clarity."
SCORE_CODES: tuple[str, ...] = ("CAND_0a1b2c3d", "CAND_4e5f6071", "CAND_89abcdef")
DEFAULT_CANDIDATES: tuple[JudgeCandidate, ...] = (
    JudgeCandidate("arm-a", "anthropic", "Answer one."),
    JudgeCandidate("arm-b", "anthropic", "Answer two."),
)
SEATS: tuple[JudgeSeat, ...] = (
    JudgeSeat("j1", "openai", ("j1",)),
    JudgeSeat("j2", "google", ("j2",)),
    JudgeSeat("j3", "xai", ("j3",)),
    JudgeSeat("j4", "mistral", ("j4",)),
)


def _request(
    candidates: tuple[JudgeCandidate, ...] = DEFAULT_CANDIDATES,
    *,
    task: str = TASK,
    rubric: str = RUBRIC,
) -> JudgeRequest:
    return JudgeRequest(task_prompt=task, rubric=rubric, candidates=candidates)


def _prompt_for(request: JudgeRequest) -> BlindPrompt:
    built = build_blind_prompt(request, SecretVault())
    assert isinstance(built, Ok)
    return built.ok


def _code_of(prompt: BlindPrompt, candidate_id: str) -> str:
    matches = [code for code, real_id in prompt.codes.items() if real_id == candidate_id]
    assert len(matches) == 1
    return matches[0]


def _scores_doc(prompt: BlindPrompt, scores: dict[str, float]) -> str:
    """Judge JSON keyed by blind code, built from real candidate ids."""
    return json.dumps({"scores": {_code_of(prompt, cid): value for cid, value in scores.items()}})


def _ok_result(stdout: str, *, returncode: int = 0, timed_out: bool = False) -> SubprocessResult:
    return SubprocessResult(
        returncode=returncode,
        stdout=stdout,
        stderr="",
        timed_out=timed_out,
        duration_ms=1.0,
    )


def _run_panel(
    request: JudgeRequest,
    scripted: dict[str, SubprocessResult],
    seats: tuple[JudgeSeat, ...] = SEATS,
) -> tuple[EvalResult[JudgePanelVerdict], FakeSubprocessPort]:
    runner = FakeSubprocessPort()
    for judge_id, result in scripted.items():
        runner.results[(judge_id,)] = result
    outcome = run_judge_panel(request, seats, runner=runner, scrubber=SecretVault(), cwd=CWD)
    return outcome, runner


def _member(verdict: JudgePanelVerdict, judge_id: str) -> JudgeMemberVerdict:
    matches = [member for member in verdict.members if member.judge_id == judge_id]
    assert len(matches) == 1
    return matches[0]


def _fourth_member(fourth: SubprocessResult | None) -> JudgeMemberVerdict:
    """Run a 4-seat panel where j1 to j3 score validly and j4 gets `fourth` (or no script)."""
    request = _request()
    valid = _scores_doc(_prompt_for(request), {"arm-a": 0.3, "arm-b": 0.6})
    scripted = {"j1": _ok_result(valid), "j2": _ok_result(valid), "j3": _ok_result(valid)}
    if fourth is not None:
        scripted["j4"] = fourth
    outcome, _ = _run_panel(request, scripted)
    assert isinstance(outcome, Ok)
    return _member(outcome.ok, "j4")


def _leaky_request(secret: str) -> JudgeRequest:
    leaky = JudgeCandidate("arm-a", "anthropic", f"result {secret} done")
    return _request((leaky, JudgeCandidate("arm-b", "anthropic", "Answer two.")))


# --- Property tests -------------------------------------------------------------------------


@pytest.mark.property
@given(secret=st.text(alphabet=string.ascii_letters + string.digits, min_size=8, max_size=24))
def test_secret_canary_blocks_prompt_and_panel(secret: str) -> None:
    # Vendor billing tokens are redacted by design; a secret that holds one is not a canary leak.
    assume(not any(token in secret.lower() for token in DEFAULT_VENDOR_BILLING_TOKENS))
    # Only test the canary when the vault itself does not already redact the secret.
    assume(secret in str(SecretVault().scrub(f"result {secret} done")))
    request = _leaky_request(secret)

    built = build_blind_prompt(request, SecretVault(), secret_canaries=(secret,))
    assert isinstance(built, Error)
    assert int(built.error.exit_code) == 5
    assert built.error.reason_code == "judge_canary_secret_leak"

    runner = FakeSubprocessPort()
    outcome = run_judge_panel(
        request,
        SEATS[:3],
        runner=runner,
        scrubber=SecretVault(),
        cwd=CWD,
        secret_canaries=(secret,),
    )
    assert isinstance(outcome, Error)
    assert int(outcome.error.exit_code) == 5
    assert outcome.error.reason_code == "judge_canary_secret_leak"
    assert runner.requests == []


@pytest.mark.property
@given(
    candidate_id=ARM_ID_STRATEGY,
    model=st.sampled_from(MODEL_NAMES),
    trial=st.from_regex(r"t[0-9]{1,4}", fullmatch=True),
)
def test_blind_prompt_hides_ids_models_and_paths(candidate_id: str, model: str, trial: str) -> None:
    workspace = f"{EVAL_TMP_ROOT}/{trial}/ws"
    trial_root = f"{EVAL_TMP_ROOT}/{trial}"
    candidate = JudgeCandidate(
        candidate_id,
        "anthropic",
        f"I am {model}; edited {workspace}/app.py as {candidate_id}",
        model_names=(model,),
        workspace_paths=(workspace,),
        trial_root_paths=(trial_root,),
    )
    prompt = _prompt_for(_request((candidate,)))
    text = str(prompt.text)

    for hidden in (candidate_id, model, workspace, trial_root):
        assert hidden not in text
    assert set(prompt.codes.values()) == {candidate_id}
    assert all(CODE_RE.fullmatch(code) for code in prompt.codes)


@pytest.mark.property
@given(
    subject=st.sampled_from(VENDOR_FAMILIES),
    others=st.lists(st.sampled_from(VENDOR_FAMILIES), min_size=2, max_size=2),
    conflict_position=st.integers(min_value=0, max_value=2),
)
def test_shared_vendor_family_blocks_the_panel(
    subject: VendorFamily, others: list[VendorFamily], conflict_position: int
) -> None:
    families = list(others)
    families.insert(conflict_position, subject)
    seats = tuple(
        JudgeSeat(f"j{index}", family, (f"j{index}",)) for index, family in enumerate(families)
    )
    request = _request((JudgeCandidate("arm-a", subject, "Answer one."),))

    outcome, runner = _run_panel(request, {}, seats)
    assert isinstance(outcome, Error)
    assert outcome.error.reason_code == "judge_vendor_conflict"
    assert runner.requests == []


@pytest.mark.property
@given(size=st.integers(min_value=0, max_value=2), subject=st.sampled_from(VENDOR_FAMILIES))
def test_panel_below_three_seats_is_rejected(size: int, subject: VendorFamily) -> None:
    seats = tuple(JudgeSeat(f"j{index}", "openai", (f"j{index}",)) for index in range(size))
    request = _request((JudgeCandidate("arm-a", subject, "Answer one."),))

    outcome, runner = _run_panel(request, {}, seats)
    assert isinstance(outcome, Error)
    assert outcome.error.reason_code == "judge_panel_too_small"
    assert runner.requests == []


_UNIT_SCORES = st.floats(min_value=0.0, max_value=1.0, allow_nan=False)
_BAD_SCORES = st.one_of(
    st.floats(max_value=-1e-6, allow_nan=False, allow_infinity=False),
    st.floats(min_value=1.000001, allow_nan=False, allow_infinity=False),
    st.sampled_from((float("nan"), float("inf"), float("-inf"))),
    st.booleans(),
)


@pytest.mark.property
@given(scores=st.fixed_dictionaries({code: _UNIT_SCORES for code in SCORE_CODES}))
def test_unit_scores_parse_from_plain_fenced_and_nested_output(scores: dict[str, float]) -> None:
    plain = json.dumps({"scores": scores})
    fenced = f"Scores follow.\n```json\n{plain}\n```\nDone."
    nested = json.dumps({"type": "result", "result": plain})

    for stdout in (plain, fenced, nested):
        parsed = parse_judge_scores(stdout, SCORE_CODES)
        assert isinstance(parsed, Ok)
        assert dict(parsed.ok) == scores


@pytest.mark.property
@given(bad=_BAD_SCORES, good=_UNIT_SCORES)
def test_out_of_range_or_non_finite_scores_are_rejected(bad: float | bool, good: float) -> None:
    scores: dict[str, float | bool] = {
        SCORE_CODES[0]: bad,
        SCORE_CODES[1]: good,
        SCORE_CODES[2]: good,
    }
    parsed = parse_judge_scores(json.dumps({"scores": scores}), SCORE_CODES)
    assert isinstance(parsed, Error)
    assert parsed.error.reason_code == "judge_invalid_score"


@pytest.mark.property
@given(
    seed=st.text(max_size=16),
    candidate_id=ARM_ID_STRATEGY,
    index=st.integers(min_value=0, max_value=64),
    other_seed=st.text(max_size=16),
    other_id=ARM_ID_STRATEGY,
    other_index=st.integers(min_value=0, max_value=64),
)
def test_blind_code_is_deterministic_and_input_sensitive(
    seed: str,
    candidate_id: str,
    index: int,
    other_seed: str,
    other_id: str,
    other_index: int,
) -> None:
    code = blind_code(seed, candidate_id, index)
    assert CODE_RE.fullmatch(code)
    assert code == blind_code(seed, candidate_id, index)
    # Each single-input change must change the code; equal inputs are the trivial case.
    if other_seed != seed:
        assert blind_code(other_seed, candidate_id, index) != code
    if other_id != candidate_id:
        assert blind_code(seed, other_id, index) != code
    if other_index != index:
        assert blind_code(seed, candidate_id, other_index) != code


# --- Example and unit tests -----------------------------------------------------------------


def test_panel_happy_path_medians_and_member_verdicts() -> None:
    request = _request()
    prompt = _prompt_for(request)
    code_a = _code_of(prompt, "arm-a")
    code_b = _code_of(prompt, "arm-b")
    plain = json.dumps({"scores": {code_a: 0.2, code_b: 0.9}})
    fenced = "Scores:\n```json\n" + json.dumps({"scores": {code_a: 0.4, code_b: 0.1}}) + "\n```"
    nested = json.dumps(
        {"type": "result", "result": json.dumps({"scores": {code_a: 0.6, code_b: 0.5}})}
    )
    invalid = json.dumps({"scores": {code_a: 1.7, code_b: 0.5}})
    scripted = {
        "j1": _ok_result(plain),
        "j2": _ok_result(fenced),
        "j3": _ok_result(nested),
        "j4": _ok_result(invalid),
    }

    outcome, runner = _run_panel(request, scripted)

    assert isinstance(outcome, Ok)
    verdict = outcome.ok
    assert verdict.panel_size == 4
    assert verdict.scored_judges == 3
    assert verdict.vendor_blind is True
    assert verdict.canary_verified is True
    assert verdict.prompt_sha256 == prompt.sha256
    assert dict(verdict.scores) == {"arm-a": 0.4, "arm-b": 0.5}

    failed = _member(verdict, "j4")
    assert failed.status == "failed"
    assert failed.reason_code == Some("judge_invalid_score")
    assert len(failed.scores) == 0
    for judge_id in ("j1", "j2", "j3"):
        assert _member(verdict, judge_id).status == "scored"

    assert len(runner.requests) == 4
    for sent in runner.requests:
        assert sent.stdin_text.is_some()
        assert sent.stdin_text.value == str(prompt.text)
        assert all(str(prompt.text) not in arg for arg in sent.argv)
        assert "arm-a" not in sent.stdin_text.value
        assert "arm-b" not in sent.stdin_text.value


def test_judge_timeout_is_reported_per_member() -> None:
    member = _fourth_member(_ok_result("", returncode=-9, timed_out=True))
    assert member.status == "failed"
    assert member.reason_code == Some("judge_timeout")


def test_nonzero_exit_is_reported_as_process_failure() -> None:
    member = _fourth_member(_ok_result("", returncode=1))
    assert member.status == "failed"
    assert member.reason_code == Some("judge_process_failed")


def test_unscripted_seat_is_reported_as_process_failure() -> None:
    member = _fourth_member(None)
    assert member.status == "failed"
    assert member.reason_code == Some("judge_process_failed")


def test_non_json_stdout_is_reported_as_invalid_json() -> None:
    member = _fourth_member(_ok_result("no json here"))
    assert member.status == "failed"
    assert member.reason_code == Some("judge_invalid_json_output")


def test_missing_candidate_code_is_reported() -> None:
    prompt = _prompt_for(_request())
    partial = json.dumps({"scores": {_code_of(prompt, "arm-a"): 0.3}})
    member = _fourth_member(_ok_result(partial))
    assert member.status == "failed"
    assert member.reason_code == Some("judge_missing_candidate_score")


def test_quorum_not_met_returns_verifier_error() -> None:
    request = _request()
    valid = _scores_doc(_prompt_for(request), {"arm-a": 0.3, "arm-b": 0.6})
    scripted = {
        "j1": _ok_result(valid),
        "j2": _ok_result("", returncode=-9, timed_out=True),
        "j3": _ok_result("", returncode=1),
    }

    outcome, _ = _run_panel(request, scripted)

    assert isinstance(outcome, Error)
    assert int(outcome.error.exit_code) == 6
    assert outcome.error.reason_code == "judge_quorum_not_met"


def test_duplicate_judge_id_is_rejected_before_any_run() -> None:
    seats = (
        JudgeSeat("j1", "openai", ("j1",)),
        JudgeSeat("j1", "google", ("j1",)),
        JudgeSeat("j2", "xai", ("j2",)),
    )

    outcome, runner = _run_panel(_request(), {}, seats)

    assert isinstance(outcome, Error)
    assert outcome.error.reason_code == "judge_duplicate_seat"
    assert runner.requests == []


def test_empty_candidates_fail_closed_in_panel_and_prompt() -> None:
    empty = _request(())

    outcome, runner = _run_panel(empty, {}, SEATS[:3])
    assert isinstance(outcome, Error)
    assert outcome.error.reason_code == "judge_subject_vendor_unknown"
    assert runner.requests == []

    built = build_blind_prompt(empty, SecretVault())
    assert isinstance(built, Error)
    assert built.error.reason_code == "judge_no_candidates"


def test_workspace_path_in_task_prompt_becomes_workspace_placeholder() -> None:
    workspace = f"{EVAL_TMP_ROOT}/t1/ws"
    request = _request(
        (JudgeCandidate("arm-a", "anthropic", "Patched app.py.", workspace_paths=(workspace,)),),
        task=f"Fix the bug in {workspace}/app.py.",
    )

    document = json.loads(str(_prompt_for(request).text))

    assert document["task_prompt"] == "Fix the bug in <WORKSPACE>/app.py."
    assert list(document["candidates"].values()) == ["Patched app.py."]


def test_vendor_word_in_task_prompt_is_kept_in_candidate_text() -> None:
    request = _request(
        (JudgeCandidate("arm-a", "anthropic", "Cites claude once."),),
        task="Compare with the claude docs.",
    )

    document = json.loads(str(_prompt_for(request).text))

    assert document["task_prompt"] == "Compare with the claude docs."
    assert list(document["candidates"].values()) == ["Cites claude once."]


def test_vendor_word_absent_from_task_prompt_is_redacted_in_candidate_text() -> None:
    request = _request(
        (JudgeCandidate("arm-a", "anthropic", "Cites claude once."),),
        task="Compare the two answers.",
    )

    document = json.loads(str(_prompt_for(request).text))

    assert list(document["candidates"].values()) == ["Cites [REDACTED_VENDOR] once."]


def test_unlisted_eval_temp_path_never_reaches_the_prompt() -> None:
    request = _request(
        (
            JudgeCandidate(
                "arm-a",
                "anthropic",
                "wrote /var/tmp/art-eval-999/t7/out.txt",
            ),
            JudgeCandidate("arm-b", "anthropic", "Answer two."),
        )
    )

    text = str(_prompt_for(request).text)

    assert "/var/tmp/art-eval-" not in text  # noqa: S108
    blinded = json.loads(text)["candidates"].values()
    assert sorted(blinded) == sorted(["Answer two.", "wrote <TRIAL_ROOT>"])


def test_prompt_digest_matches_text_and_panel_verdict() -> None:
    request = _request()
    prompt = _prompt_for(request)
    expected = hashlib.sha256(str(prompt.text).encode()).hexdigest()
    assert prompt.sha256 == expected

    scripted = {
        "j1": _ok_result(_scores_doc(prompt, {"arm-a": 0.1, "arm-b": 0.2})),
        "j2": _ok_result(_scores_doc(prompt, {"arm-a": 0.3, "arm-b": 0.4})),
        "j3": _ok_result(_scores_doc(prompt, {"arm-a": 0.5, "arm-b": 0.6})),
    }
    outcome, _ = _run_panel(request, scripted)

    assert isinstance(outcome, Ok)
    assert outcome.ok.prompt_sha256 == expected
