"""Hypothesis properties: ids, splits, sentinels, trust gating, budgets, redaction, scoring."""

from __future__ import annotations

import json
import keyword
import re
from collections.abc import Callable
from typing import TYPE_CHECKING, Final, Literal

import pytest
from expression import NOTHING, Error, Ok, Some
from hypothesis import HealthCheck, given, settings, strategies as st

from artagon_eval_core.domain.primitives import (
    SAFE_ID_PATTERN,
    ArmId,
    CampaignId,
    HmacKeyId,
    SafeId,
    TaskId,
    TrialId,
)
from artagon_eval_core.plugins.contracts import OfflineScoringRequest, TelemetryExportRequest
from artagon_eval_core.ports.effects import TrialTraceSummary
from artagon_eval_waza.compiler import compile_waza_suite, plan_benchmark
from artagon_eval_waza.compiler.code_guard import validate_code_expression, validate_program_command
from artagon_eval_waza.compiler.tasks import normalize_waza_split, sanitize_task_id
from artagon_eval_waza.exporter import ingest_waza_outcome
from artagon_eval_waza.exporter.scoring import score_traces
from artagon_eval_waza.plugin import create_sink_adapter

if TYPE_CHECKING:
    from conftest import WazaEnv

pytestmark = pytest.mark.property
FIXTURE_SAFE: Final = settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
type Factory = Callable[[], WazaEnv]
type Status = Literal["completed", "failed", "timeout", "quota_censored", "multiplexer_failed"]

ALIASES: Final[tuple[tuple[str, str], ...]] = (
    ("train", "train"),
    ("development", "train"),
    ("val", "val"),
    ("validation", "val"),
    ("selection", "val"),
    ("test", "test"),
    ("holdout", "test"),
)
STATUSES: Final[tuple[Status, ...]] = (
    "completed",
    "failed",
    "timeout",
    "quota_censored",
    "multiplexer_failed",
)
INTERPRETERS: Final[tuple[str, ...]] = (
    "sh",
    "bash",
    "zsh",
    "python",
    "python3",
    "python3.12",
    "node",
)
pad = st.text(alphabet=" \t", max_size=3)


def _recase(text: str, mask: list[bool]) -> str:
    return "".join(
        ch.upper() if index < len(mask) and mask[index] else ch for index, ch in enumerate(text)
    )


@given(st.text(max_size=200))
def test_sanitized_task_ids_are_safe_and_idempotent(raw: str) -> None:
    clean = sanitize_task_id(raw)
    assert re.fullmatch(SAFE_ID_PATTERN, clean)
    assert sanitize_task_id(clean) == clean


@given(st.sampled_from(ALIASES), st.lists(st.booleans(), max_size=12), pad, pad)
def test_split_aliases_normalize_case_and_space_insensitively(
    alias: tuple[str, str], mask: list[bool], left: str, right: str
) -> None:
    raw, expected = alias
    assert normalize_waza_split(f"{left}{_recase(raw, mask)}{right}") == Ok(Some(expected))


@given(
    st.text(min_size=1, max_size=20).filter(
        lambda t: t.strip().lower() not in {a for a, _ in ALIASES}
    )
)
def test_unknown_split_labels_fail_closed(raw: str) -> None:
    result = normalize_waza_split(raw)
    assert isinstance(result, Error)
    assert result.error.reason_code == "invalid_task_split"


@FIXTURE_SAFE
@given(st.sampled_from(("", "default", "auto")), st.lists(st.booleans(), max_size=8), pad, pad)
def test_model_sentinels_always_compile_to_nothing(
    env_factory: Factory, sentinel: str, mask: list[bool], left: str, right: str
) -> None:
    env = env_factory()
    model = json.dumps(f"{left}{_recase(sentinel, mask)}{right}")
    env.put_eval(
        f"config:\n  model: {model}\ntasks: [tasks/a.yaml]\n",
        {"tasks/a.yaml": "id: a\nsplit: train\nprompt: go\n"},
    )
    suite = compile_waza_suite(env.ports.fs, env.REPO, env.EVAL_REL, trust_suite_code=False)
    assert isinstance(suite, Ok), suite
    assert suite.ok.config.model == NOTHING
    plan = plan_benchmark(suite.ok, allow_unsplit_v1=False, request_model=NOTHING)
    assert isinstance(plan, Ok)
    assert plan.ok.model == NOTHING


@FIXTURE_SAFE
@given(
    st.lists(
        st.sampled_from(("regex", "file", "keyword", "text", "code", "program")),
        min_size=1,
        max_size=5,
    )
)
def test_suite_code_graders_require_trust(env_factory: Factory, kinds: list[str]) -> None:
    env = env_factory()
    graders = "".join(
        f"  - type: {kind}\n    config: {{assertions: ['len(output) > 0'], command: ['./check']}}\n"
        for kind in kinds
    )
    env.put_eval(
        "tasks: [tasks/a.yaml]\n", {"tasks/a.yaml": f"id: a\nprompt: go\ngraders:\n{graders}"}
    )
    untrusted = compile_waza_suite(env.ports.fs, env.REPO, env.EVAL_REL, trust_suite_code=False)
    trusted = compile_waza_suite(env.ports.fs, env.REPO, env.EVAL_REL, trust_suite_code=True)
    assert isinstance(trusted, Ok), trusted
    executes_code = bool({"code", "program"} & set(kinds))
    assert trusted.ok.executes_suite_code is executes_code
    if executes_code:
        assert isinstance(untrusted, Error)
        assert untrusted.error.reason_code == "untrusted_waza_grader_code"
    else:
        assert isinstance(untrusted, Ok)


@given(
    st.from_regex(r"[a-z]{1,8}", fullmatch=True).filter(lambda s: not keyword.iskeyword(s)),
    st.sampled_from(("__class__", "__globals__", "f_globals", "gi_frame")),
)
def test_code_guard_rejects_reflection_attributes(name: str, attr: str) -> None:
    result = validate_code_expression(f"{name}.{attr}")
    assert isinstance(result, Error)
    assert result.error.reason_code == "unsafe_waza_code_expression"


@given(
    st.sampled_from(INTERPRETERS),
    st.sampled_from(("", "/usr/bin/", "/opt/x/", "./")),
    st.lists(st.text(min_size=1, max_size=5).filter(lambda t: "\0" not in t), max_size=3),
)
def test_program_guard_rejects_interpreters_anywhere_on_path(
    interp: str, prefix: str, args: list[str]
) -> None:
    result = validate_program_command((f"{prefix}{interp}", *args))
    assert isinstance(result, Error)
    assert result.error.reason_code == "unsafe_shell_python_grader"


@FIXTURE_SAFE
@given(
    st.integers(min_value=1, max_value=4),
    st.integers(min_value=1, max_value=3),
    st.integers(min_value=1, max_value=14),
)
def test_copilot_sdk_launches_iff_budget_covers_sessions(
    env_factory: Factory, tasks: int, trials: int, budget: int
) -> None:
    env = env_factory()
    refs = ", ".join(f"tasks/t{i}.yaml" for i in range(tasks))
    env.put_eval(
        f"config: {{trials_per_task: {trials}, model: auto}}\ntasks: [{refs}]\n",
        {f"tasks/t{i}.yaml": f"id: t{i}\nsplit: train\nprompt: go\n" for i in range(tasks)},
    )
    env.install_binary()
    out = env.outcome_path()
    argv = (str(env.BINARY), "run", str(env.REPO / env.EVAL_REL), "--output", str(out))
    env.ports.subprocess.results[argv] = env.result("ok")
    env.ports.fs.files[out] = (env.FIXTURES / "sample_outcome.json").read_bytes()
    result = env.run(env.request(waza_mode="copilot-sdk", max_cli_launches=budget))
    launched = any(req.argv[1:2] == ("run",) for req in env.ports.subprocess.requests)
    if tasks * trials <= budget:
        assert isinstance(result, Ok), result
        assert result.ok.cli_launches_used == tasks * trials
        assert launched
    else:
        assert isinstance(result, Error)
        assert result.error.reason_code == "launch_budget_exhausted"
        assert not launched


def _traces(
    statuses: list[Status], outputs: list[str], campaign: str, env: WazaEnv
) -> tuple[TrialTraceSummary, ...]:
    return tuple(
        TrialTraceSummary(
            trial_id=TrialId(f"t{i:03d}"),
            campaign_id=CampaignId(campaign),
            arm_id=ArmId("claude-sub"),
            task_id=TaskId(f"task-{i % 3}"),
            harness="claude",
            status=status,
            final_output_text=Some(env.deps.scrubber.scrub(text)) if text else NOTHING,
        )
        for i, (status, text) in enumerate(zip(statuses, outputs, strict=False))
    )


@FIXTURE_SAFE
@given(
    st.lists(st.sampled_from(STATUSES), min_size=1, max_size=8),
    st.lists(
        st.text(
            alphabet=st.characters(min_codepoint=33, max_codepoint=126), min_size=6, max_size=24
        ),
        min_size=8,
        max_size=8,
    ),
    st.booleans(),
)
def test_export_never_leaks_raw_output_and_round_trips(
    env_factory: Factory, statuses: list[Status], outputs: list[str], hashed: bool
) -> None:
    env = env_factory()
    outputs = [f"leak:{text}" for text in outputs]
    traces = _traces(statuses, outputs, env.CAMPAIGN, env)
    extra: dict[str, object] = {"hash_holdout_payloads": hashed, "out_path": env.run_dir}
    if hashed:
        minted = env.ports.custody.mint_campaign_key(CampaignId(env.CAMPAIGN))
        assert isinstance(minted, Ok)
        extra["hmac_key_id"] = minted.ok
    request = TelemetryExportRequest.model_validate(
        {"sink_name": "waza-outcome", "campaign_id": env.CAMPAIGN, "traces": traces} | extra
    )
    receipt = create_sink_adapter().export_traces(request, env.deps)
    assert isinstance(receipt, Ok), receipt
    assert receipt.ok.exported_trial_count == len(traces)
    raw = env.ports.fs.files[env.run_dir.path / "claude-sub.waza-outcome.json"]
    for text in outputs[: len(statuses)]:
        assert text.encode() not in raw
    ingested = ingest_waza_outcome(raw.decode("utf-8"))
    assert isinstance(ingested, Ok), ingested
    runs = [run for task in ingested.ok.tasks for run in task.runs]
    assert len(runs) == len(traces)
    assert all(run.final_output.startswith("hmac-sha256:") == hashed for run in runs)


@FIXTURE_SAFE
@given(st.lists(st.sampled_from(STATUSES), max_size=12))
def test_offline_scores_are_bounded_deterministic_and_predict_free(
    env_factory: Factory, statuses: list[Status]
) -> None:
    env = env_factory()
    traces = _traces(statuses, [""] * len(statuses), env.CAMPAIGN, env)
    request = OfflineScoringRequest(
        sink_name="mlflow",
        traces=traces,
        scorer_ids=(SafeId("task_completion"), SafeId("error_free"), SafeId("pass_rate")),
        hmac_key_id=HmacKeyId(env.CAMPAIGN),
    )
    first = score_traces(request)
    assert isinstance(first, Ok)
    assert first == score_traces(request)
    assert first.ok.predict_fn_used is False
    assert all(0.0 <= score <= 1.0 for score in first.ok.mean_scores.values())
    expected = statuses.count("completed") / len(statuses) if statuses else 0.0
    assert first.ok.mean_scores["task_completion"] == pytest.approx(expected)
    assert first.ok.mean_scores["pass_rate"] == first.ok.mean_scores["task_completion"]
