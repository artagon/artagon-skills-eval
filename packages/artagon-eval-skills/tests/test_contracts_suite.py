"""Unit and Hypothesis property tests for eval-v2 suite, result, and inventory contracts."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Final

import pytest
from expression import NOTHING, Error, Ok, Some
from hypothesis import given, strategies as st

from artagon_eval_core.domain.errors import EvalError, EvalResult, NormativeExitCode
from artagon_eval_skills.contracts import (
    CONTRACT_V2,
    EvalCaseV2,
    ExecutionEvalSuite,
    LaneRecord,
    SkillEvalResultRecord,
    SkillEvalSuiteV2,
    SuiteExpectations,
    TriggerEvalSuite,
    bundle_results,
    check_suite_pair,
    load_eval_suite,
    load_packaged_execution_rubric,
    load_packaged_rubric,
    parse_eval_suite,
    parse_execution_suite,
    parse_inventory,
    parse_trigger_suite,
    validate_skill_eval_result,
)

SHA: Final[str] = "a" * 64
SPLIT_ALIASES: Final[dict[str, str]] = {
    "train": "train",
    "development": "train",
    "val": "val",
    "selection": "val",
    "test": "test",
    "holdout": "test",
}


def _case(case_id: int, split: str, family: str, prompt: str | None = None) -> dict[str, object]:
    return {
        "id": case_id,
        "prompt": prompt if prompt is not None else f"prompt number {case_id}",
        "expectations": [f"expectation {case_id}"],
        "split": split,
        "task_family": family,
    }


def _suite(*cases: dict[str, object]) -> dict[str, object]:
    return {"skill_name": "demo-skill", "contract_version": CONTRACT_V2, "evals": list(cases)}


def _result(**overrides: object) -> dict[str, object]:
    ref = {"ref": "symbolic:evidence", "sha256": SHA}
    base: dict[str, object] = {
        "schema": "artagon/skill-eval-result/v1",
        "plugin": "artagon-demo",
        "run_id": "run-1",
        "source": {"ref": "symbolic:source", "sha256": SHA},
        "cases": {"ref": "symbolic:cases", "sha256": SHA},
        "rubric_version": "plan-v1",
        "adapter_version": "adapter-1",
        "evaluation_tier": "plan",
        "partial": False,
        "legacy": False,
        "legacy_reason": None,
        "eligible_for_scoring": True,
        "lanes": {"main": {"cli": "claude", "requested_model": "opus", "observed_model": "opus"}},
        "results": {
            "main": [{"case_id": "c1", "passed": True, "score": 1, "evidence_refs": [ref]}]
        },
        "evidence_refs": [ref],
    }
    return {**base, **overrides}


def _legacy_lane(requested: str, observed: str) -> dict[str, object]:
    lane = {"cli": None, "requested_model": requested, "observed_model": observed}
    return _result(
        legacy=True,
        legacy_reason="historical summary",
        eligible_for_scoring=False,
        lanes={"main": lane},
    )


def _ok[T](result: EvalResult[T]) -> T:
    match result:
        case Ok(value):
            return value
        case Error(err):
            pytest.fail(f"expected Ok, got {err.kind}/{err.reason_code}")


def _err[T](result: EvalResult[T]) -> EvalError:
    match result:
        case Ok(_):
            pytest.fail("expected Error, got Ok")
        case Error(err):
            return err


# --- Split alias normalization ---------------------------------------------------------


@pytest.mark.property
@given(
    alias=st.sampled_from(sorted(SPLIT_ALIASES)),
    upper=st.booleans(),
    pad=st.sampled_from(["", " ", "\t"]),
)
def test_split_aliases_normalize_to_canonical(alias: str, upper: bool, pad: str) -> None:
    token = f"{pad}{alias.upper() if upper else alias}{pad}"
    suite = _ok(parse_eval_suite(_suite(_case(1, token, "fam"))))
    assert suite.evals[0].split == Some(SPLIT_ALIASES[alias])


@pytest.mark.property
@given(token=st.text(max_size=12).filter(lambda t: t.strip().lower() not in SPLIT_ALIASES))
def test_unknown_split_fails_with_split_data_error(token: str) -> None:
    err = _err(parse_eval_suite(_suite(_case(1, token, "fam"))))
    assert err.kind == "split_data"
    assert err.exit_code == NormativeExitCode.DATA_SPLIT_ERROR


def test_non_string_split_fails_with_split_data_error() -> None:
    row = {**_case(1, "train", "fam"), "split": 3}
    assert _err(parse_eval_suite(_suite(row))).exit_code == 65


# --- Strict, closed suite models -------------------------------------------------------


@pytest.mark.property
@given(
    key=st.text(alphabet="abcdefghijklmnopqrstuvwxyz_", min_size=1, max_size=16).filter(
        lambda k: k not in EvalCaseV2.model_fields
    )
)
def test_unknown_case_key_is_rejected(key: str) -> None:
    err = _err(parse_eval_suite(_suite({**_case(1, "train", "fam"), key: "x"})))
    assert err.exit_code == NormativeExitCode.SCHEMA_USAGE


@pytest.mark.parametrize("value", [1, 0, "true"])
def test_critical_rejects_non_bool(value: object) -> None:
    row = {**_case(1, "train", "fam"), "critical": value}
    assert _err(parse_eval_suite(_suite(row))).exit_code == 2


def test_v2_requires_task_family() -> None:
    row = _case(1, "train", "fam")
    del row["task_family"]
    err = _err(parse_eval_suite(_suite(row)))
    assert (err.kind, err.reason_code) == ("split_data", "missing_task_family")


def test_v2_requires_split() -> None:
    row = _case(1, "train", "fam")
    del row["split"]
    assert _err(parse_eval_suite(_suite(row))).reason_code == "missing_task_split"


def test_v1_suite_allows_missing_split() -> None:
    row = {"id": 1, "prompt": "p", "expectations": ["e"]}
    suite = _ok(parse_eval_suite({"skill_name": "demo-skill", "evals": [row]}))
    assert suite.evals[0].split is NOTHING


def test_task_family_leak_is_split_data_error() -> None:
    doc = _suite(_case(1, "train", "shared"), _case(2, "test", "shared"))
    err = _err(parse_eval_suite(doc))
    assert (err.reason_code, err.exit_code) == ("task_family_split_leak", 65)


def test_prompt_overlap_across_splits_is_isolation_tamper() -> None:
    doc = _suite(_case(1, "train", "a", "same  prompt"), _case(2, "val", "b", "same prompt"))
    err = _err(parse_eval_suite(doc))
    assert (err.reason_code, err.exit_code) == ("holdout_split_contaminated", 5)


def test_duplicate_case_ids_rejected() -> None:
    doc = _suite(_case(1, "train", "a"), {**_case(2, "train", "b"), "id": 1})
    assert _err(parse_eval_suite(doc)).exit_code == 2


def test_behavior_case_rejects_files() -> None:
    row = {**_case(1, "train", "a"), "files": ["fixtures/x.txt"]}
    assert _err(parse_eval_suite(_suite(row))).exit_code == 2


def test_row_contract_mismatch_rejected() -> None:
    row = {**_case(1, "train", "a"), "contract_version": "artagon/skill-evals/v1"}
    assert _err(parse_eval_suite(_suite(row))).exit_code == 2


def test_expectations_bind_skill_and_rubric(tmp_path: Path) -> None:
    evals = tmp_path / "other-skill" / "evals"
    evals.mkdir(parents=True)
    path = evals / "evals.json"
    _ = path.write_text(json.dumps(_suite(_case(1, "train", "a"))), encoding="utf-8")
    assert _err(load_eval_suite(path)).reason_code == "skill_name_mismatch"
    doc = {**_suite(_case(1, "train", "a")), "rubric_version": "plan-v0"}
    expect = SuiteExpectations(rubric_version="plan-v1")
    assert _err(parse_eval_suite(doc, expect=expect)).reason_code == "unsupported_rubric_version"


def test_suite_models_are_strict_and_frozen() -> None:
    suite = _ok(parse_eval_suite(_suite(_case(1, "train", "a"))))
    assert isinstance(suite, SkillEvalSuiteV2)
    config = SkillEvalSuiteV2.model_config
    assert (config.get("frozen"), config.get("strict"), config.get("extra")) == (
        True,
        True,
        "forbid",
    )


# --- Trigger and execution suites ------------------------------------------------------


def test_trigger_array_and_object_forms() -> None:
    rows = [{"query": "use it", "should_trigger": True}]
    array_suite = _ok(parse_trigger_suite(rows))
    assert array_suite.contract_version == "artagon/skill-evals/v1"
    obj = {"skill_name": "demo-skill", "queries": [{**rows[0], "split": "selection"}]}
    obj_suite = _ok(parse_trigger_suite(obj))
    assert isinstance(obj_suite, TriggerEvalSuite)
    assert obj_suite.triggers[0].split == Some("val")


def test_trigger_object_form_requires_v2_and_unique_queries() -> None:
    v1 = {
        "contract_version": "artagon/skill-evals/v1",
        "triggers": [{"query": "q", "should_trigger": True}],
    }
    assert _err(parse_trigger_suite(v1)).reason_code == "trigger_object_requires_v2"
    dup = [{"query": "q", "should_trigger": True}, {"query": "q", "should_trigger": False}]
    assert _err(parse_trigger_suite(dup)).exit_code == 2


def test_suite_pair_detects_cross_file_family_leak() -> None:
    evals = _ok(parse_eval_suite(_suite(_case(1, "train", "fam"))))
    triggers = _ok(
        parse_trigger_suite(
            {
                "triggers": [
                    {"query": "q", "should_trigger": True, "split": "test", "task_family": "fam"}
                ]
            }
        )
    )
    assert _err(check_suite_pair(evals, triggers)).reason_code == "task_family_split_leak"


def _execution_doc(files: list[object], **extra: object) -> dict[str, object]:
    row = {**_case(1, "train", "fam"), "files": files, **extra}
    return {
        "skill_name": "demo-skill",
        "contract_version": CONTRACT_V2,
        "evaluation_tier": "execution",
        "rubric_version": "execution-v1",
        "evals": [row],
    }


def test_execution_suite_accepts_confined_and_inline_fixtures() -> None:
    files: list[object] = ["fixtures/a.txt", {"path": "fixtures/b.txt", "content": "x=1\n"}]
    assertion = {"type": "output_keyword", "keywords": ["x"]}
    suite = _ok(parse_execution_suite(_execution_doc(files, trace_assertions=assertion)))
    assert isinstance(suite, ExecutionEvalSuite)
    assert len(suite.evals[0].files) == 2
    assert suite.evals[0].trace_assertions[0].type == "output_keyword"


@pytest.mark.parametrize(
    "bad",
    ["/abs/x", "../x", "a/../x", "a\\b", "a/", "a//b", "C:/x", "./x", "x\u0001"],
)
def test_execution_suite_rejects_unconfined_paths(bad: str) -> None:
    assert _err(parse_execution_suite(_execution_doc([bad]))).exit_code == 2


def test_execution_assertion_rejects_unknown_keys() -> None:
    assertion = {"type": "behavior", "max_tool_calls": 2, "surprise": True}
    doc = _execution_doc([], trace_assertions=[assertion])
    assert _err(parse_execution_suite(doc)).exit_code == 2


def test_packaged_rubrics_load_lazily() -> None:
    rubric = _ok(load_packaged_rubric())
    execution = _ok(load_packaged_execution_rubric())
    assert (rubric.tier, rubric.version) == ("plan", "plan-v1")
    assert (execution.tier, execution.version) == ("execution", "execution-v1")
    assert rubric.rubric_text(CONTRACT_V2).startswith("Evaluation tier: plan; rubric: plan-v1;")


# --- Promoted result records -----------------------------------------------------------


def test_valid_result_record() -> None:
    record = _ok(validate_skill_eval_result(_result()))
    assert isinstance(record, SkillEvalResultRecord)
    assert record.lanes["main"].requested_model == Some("opus")


@pytest.mark.property
@given(
    sentinel=st.sampled_from(["", "default", "auto"]),
    upper=st.booleans(),
    pad=st.sampled_from(["", " ", "  "]),
)
def test_lane_model_sentinels_parse_to_nothing(sentinel: str, upper: bool, pad: str) -> None:
    token = f"{pad}{sentinel.upper() if upper else sentinel}{pad}"
    payload = {"cli": "codex", "requested_model": token, "observed_model": token}
    lane = LaneRecord.model_validate_json(json.dumps(payload))
    assert lane.requested_model is NOTHING
    assert lane.observed_model is NOTHING


@pytest.mark.property
@given(sentinel=st.sampled_from(["default", "auto"]), upper=st.booleans())
def test_legacy_record_sentinels_parse_to_nothing(sentinel: str, upper: bool) -> None:
    token = sentinel.upper() if upper else sentinel
    lane = _ok(validate_skill_eval_result(_legacy_lane(token, token))).lanes["main"]
    assert lane.requested_model is NOTHING
    assert lane.observed_model is NOTHING


@pytest.mark.property
@given(token=st.sampled_from(["auto", "default", "AUTO", "Default"]))
def test_non_legacy_sentinel_model_is_unknown_provenance(token: str) -> None:
    lane = {"cli": "claude", "requested_model": token, "observed_model": "opus"}
    assert _err(validate_skill_eval_result(_result(lanes={"main": lane}))).exit_code == 2


@pytest.mark.property
@given(model=st.from_regex(r"[A-Za-z0-9][A-Za-z0-9._:/+-]{0,20}", fullmatch=True))
def test_concrete_models_are_kept(model: str) -> None:
    if model.strip().lower() in {"default", "auto"}:
        return
    lane = _ok(validate_skill_eval_result(_legacy_lane(model, model))).lanes["main"]
    assert lane.requested_model == Some(model)


@pytest.mark.property
@given(cli=st.sampled_from(["kimi", "KIMI", "Kimi", "kimi-cli", "moonshot"]))
def test_kimi_lane_cli_is_rejected(cli: str) -> None:
    lane = {"cli": cli, "requested_model": "opus", "observed_model": "opus"}
    err = _err(validate_skill_eval_result(_result(lanes={"main": lane})))
    assert err.kind == "schema_usage"


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"rubric_version": "plan-v9"}, "result_schema_validation_failed"),
        ({"partial": True}, "result_schema_validation_failed"),
        ({"plugin": "Artagon-x"}, "result_schema_validation_failed"),
        ({"run_id": "unknown"}, "invalid_result"),
        ({"legacy_reason": "line\nbreak"}, "control_characters_in_result"),
        ({"results": {"other": []}}, "result_schema_validation_failed"),
    ],
)
def test_invalid_result_records(overrides: dict[str, object], reason: str) -> None:
    assert _err(validate_skill_eval_result(_result(**overrides))).reason_code == reason


def test_lane_tables_must_match() -> None:
    ref = {"ref": "symbolic:e", "sha256": SHA}
    rows = [{"case_id": "c1", "passed": True, "score": 0.5, "evidence_refs": [ref]}]
    doc = _result(results={"other": rows})
    assert _err(validate_skill_eval_result(doc)).reason_code == "invalid_result"


def test_conflicting_digest_and_sensitive_refs_rejected() -> None:
    conflict = _result(evidence_refs=[{"ref": "symbolic:source", "sha256": "b" * 64}])
    assert _err(validate_skill_eval_result(conflict)).reason_code == "invalid_result"
    secret = _result(evidence_refs=[{"ref": "keys/id_rsa", "sha256": SHA}])
    assert _err(validate_skill_eval_result(secret)).reason_code == "invalid_result"


def test_tier_support_uses_inventory() -> None:
    inventory = _ok(
        parse_inventory(
            {
                "schema": "artagon/skill-eval-inventory/v1",
                "contract_version": "artagon/skill-evals/v1",
                "rubric": "configs/skill_eval_rubric.json",
                "formats": {"evals.json": {"kind": "behavior", "reader": "r", "tier": "plan"}},
                "tiers": {"plan": {"supported": False, "requires": "nothing yet"}},
            }
        )
    )
    err = _err(validate_skill_eval_result(_result(), inventory=inventory))
    assert err.reason_code == "evaluation_tier_unsupported_for_scoring"


def test_bundle_results() -> None:
    record = _ok(validate_skill_eval_result(_result()))
    bundle = _ok(bundle_results((record,)))
    assert bundle.eligible_records() == (record,)
    assert _err(bundle_results(())).reason_code == "empty_result_bundle"
    assert _err(bundle_results((record, record))).reason_code == "invalid_result_bundle"


# --- Zero import-time disk I/O ---------------------------------------------------------

_IMPORT_PROBE: Final[str] = """
import builtins, io, os, pathlib, importlib.resources as resources
import pydantic, expression, rpds
import artagon_eval_core.domain.errors, artagon_eval_core.domain.model_spec
import artagon_eval_core.domain.splits, artagon_eval_core.domain.types
reads = []
def deny(name):
    def _blocked(*args, **kwargs):
        reads.append(name)
        raise AssertionError(f"import-time read via {name}")
    return _blocked
builtins.open = deny("open"); io.open = deny("io.open"); os.open = deny("os.open")
pathlib.Path.read_text = deny("read_text"); pathlib.Path.read_bytes = deny("read_bytes")
pathlib.Path.open = deny("Path.open"); resources.files = deny("resources.files")
import artagon_eval_skills.contracts
import artagon_eval_skills.contracts.suite, artagon_eval_skills.contracts.results
import artagon_eval_skills.contracts.inventory, artagon_eval_skills.contracts.overlays
print("reads=" + ",".join(reads))
"""


@pytest.mark.property
def test_contract_import_performs_zero_disk_reads() -> None:
    proc = subprocess.run(
        [sys.executable, "-c", _IMPORT_PROBE],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "reads="
