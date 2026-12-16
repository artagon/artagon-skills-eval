"""Tests for the DSPy SKILL.md adapter: parsing, candidate integrity, SDK gating, and scoring."""

from __future__ import annotations

import hashlib
import subprocess
import sys
import types
from types import ModuleType

import pytest
from expression import Error, Ok
from hypothesis import example, given, strategies as st
from pydantic import ValidationError

from artagon_eval_core.domain.errors import (
    AdapterUnavailableError,
    EvalError,
    EvalResult,
    IsolationTamperError,
    NormativeExitCode,
    SchemaUsageError,
)
from artagon_eval_core.domain.pareto_policies import make_candidate_sha256
from artagon_eval_core.plugins.contracts import QuarantinedTaskItem
from artagon_eval_dspy.dspy_module import (
    MAX_CANDIDATE_BYTES,
    SkillDocument,
    parse_skill_md,
    require_sdks,
    validate_candidate,
)
from artagon_eval_dspy.evaluation import brevity_score, score_response, unfence_candidate

VALID_DOC = "---\nname: demo\ndescription: d\n---\nBody text.\n"


def _ok[T](result: EvalResult[T]) -> T:
    assert isinstance(result, Ok)
    return result.ok


def _err[T](result: EvalResult[T]) -> EvalError:
    assert isinstance(result, Error)
    return result.error


def _seed() -> SkillDocument:
    return _ok(parse_skill_md(VALID_DOC))


def _task(response_targets: tuple[str, ...] = ("Includes status=ready",)) -> QuarantinedTaskItem:
    return QuarantinedTaskItem(
        task_id="t1",
        split="train",
        prompt="Return status.",
        expected_output="status=ready",
        expectations=response_targets,
        content_sha256=hashlib.sha256(b"t1").hexdigest(),
    )


class _FakeDspy(types.ModuleType):
    def configure_cache(self, *, enable_disk_cache: bool, enable_memory_cache: bool) -> None:
        assert enable_disk_cache is False
        assert enable_memory_cache is False


def test_valid_skill_md_round_trips_byte_for_byte() -> None:
    doc = _ok(parse_skill_md(VALID_DOC))
    assert doc.render() == VALID_DOC
    assert doc.name() == "demo"


def test_nul_byte_is_isolation_tamper() -> None:
    err = _err(parse_skill_md("---\nname: demo\n---\nbody\x00"))
    assert err.exit_code == NormativeExitCode.ISOLATION_TAMPER
    assert err.reason_code == "candidate_contains_nul"


def test_oversize_candidate_is_schema_error() -> None:
    text = VALID_DOC + "x" * MAX_CANDIDATE_BYTES
    err = _err(parse_skill_md(text))
    assert err.exit_code == NormativeExitCode.SCHEMA_USAGE
    assert err.reason_code == "candidate_oversize"


def test_missing_frontmatter_is_schema_error() -> None:
    err = _err(parse_skill_md("name: demo\nbody only\n"))
    assert err.exit_code == NormativeExitCode.SCHEMA_USAGE
    assert err.reason_code == "skill_frontmatter_missing"


def test_missing_name_is_schema_error() -> None:
    err = _err(parse_skill_md("---\ndescription: d\n---\nBody\n"))
    assert err.exit_code == NormativeExitCode.SCHEMA_USAGE
    assert err.reason_code == "skill_frontmatter_incomplete"


@pytest.mark.parametrize(
    "frontmatter",
    [
        "name: demo\nname: injected\ndescription: d",
        "'name': demo\ndescription: d\nname: injected",
        "- name: demo",
        "name: [invalid",
    ],
)
def test_invalid_or_duplicate_frontmatter_is_rejected(frontmatter: str) -> None:
    err = _err(parse_skill_md(f"---\n{frontmatter}\n---\nBody\n"))
    assert err.reason_code == "skill_frontmatter_incomplete"


def test_changed_name_violates_frontmatter_integrity() -> None:
    err = _err(validate_candidate(_seed(), "---\nname: other\ndescription: d\n---\nBody\n"))
    assert err.exit_code == NormativeExitCode.SCHEMA_USAGE
    assert err.reason_code == "frontmatter_integrity_violation"


def test_added_frontmatter_key_is_rejected() -> None:
    text = "---\nname: demo\ndescription: d\nextra: x\n---\nBody\n"
    err = _err(validate_candidate(_seed(), text))
    assert err.exit_code == NormativeExitCode.SCHEMA_USAGE


def test_body_only_change_is_accepted() -> None:
    candidate = _ok(validate_candidate(_seed(), "---\nname: demo\ndescription: d\n---\nNew body\n"))
    assert candidate.body == "New body\n"


def _no_import(name: str) -> ModuleType:
    msg = f"importer must not be called for {name}"
    raise AssertionError(msg)


def test_missing_sdk_module_is_adapter_unavailable() -> None:
    def missing(name: str) -> ModuleType:
        raise ModuleNotFoundError(name)

    err = _err(require_sdks(("dspy",), adapter_name="dspy-gepa", importer=missing))
    assert isinstance(err, AdapterUnavailableError)
    assert err.exit_code == NormativeExitCode.ADAPTER_UNAVAILABLE
    assert err.reason_code == "optional_sdk_missing"
    assert err.install_extra == "dspy"
    assert err.adapter_name == "dspy-gepa"


def test_unsupported_dspy_version_is_adapter_unavailable() -> None:
    err = _err(
        require_sdks(
            ("dspy",),
            adapter_name="dspy-gepa",
            importer=lambda name: _FakeDspy(name),
            version_of=lambda _name: "3.4.1",
        )
    )
    assert err.exit_code == NormativeExitCode.ADAPTER_UNAVAILABLE
    assert err.reason_code == "optional_sdk_version_unsupported"


def test_supported_versions_return_both_handles() -> None:
    versions = {"dspy": "3.5.2", "gepa": "0.1.4"}
    handles = _ok(
        require_sdks(
            ("dspy", "gepa"),
            adapter_name="dspy-gepa",
            importer=lambda name: _FakeDspy(name) if name == "dspy" else types.ModuleType(name),
            version_of=versions.__getitem__,
        )
    )
    assert handles.names == ("dspy", "gepa")
    assert len(handles.modules) == 2


@pytest.mark.parametrize("version", ["3.5.0a1", "3.5.0.dev0"])
def test_prerelease_dspy_versions_are_rejected(version: str) -> None:
    err = _err(
        require_sdks(
            ("dspy",),
            adapter_name="dspy-gepa",
            importer=lambda name: _FakeDspy(name),
            version_of=lambda _name: version,
        )
    )
    assert err.reason_code == "optional_sdk_version_unsupported"


@pytest.mark.parametrize("failure", [RuntimeError("private"), OSError("private")])
def test_sdk_initialization_failures_are_redacted(failure: Exception) -> None:
    def broken_import(_name: str) -> ModuleType:
        raise failure

    err = _err(require_sdks(("dspy",), adapter_name="dspy-gepa", importer=broken_import))
    assert err.reason_code == "optional_sdk_initialization_failed"
    assert "private" not in str(err)


def test_empty_sdk_request_never_imports() -> None:
    handles = _ok(require_sdks((), adapter_name="dspy-gepa", importer=_no_import, version_of=str))
    assert handles.names == ()
    assert handles.modules == ()


def test_lazy_import_keeps_sdks_out_of_sys_modules() -> None:
    script = (
        "import sys, artagon_eval_dspy.plugin, artagon_eval_dspy.gepa_runner, "
        "artagon_eval_dspy.dspy_module; "
        "assert 'dspy' not in sys.modules and 'gepa' not in sys.modules"
    )
    completed = subprocess.run(
        [sys.executable, "-c", script], check=False, capture_output=True, text=True
    )
    assert completed.returncode == 0, completed.stderr


def test_score_response_counts_matched_targets() -> None:
    task = _task(("Includes summary=clean",))
    assert score_response(task, "STATUS=READY and summary=clean") == 1.0
    assert score_response(task, "status=ready only") == 0.5
    assert score_response(task, "nothing relevant") == 0.0


def test_brevity_score_examples() -> None:
    small = SkillDocument(frontmatter="name: demo", body="")
    assert 0.99 < brevity_score(small) < 1.0
    huge = SkillDocument(frontmatter="name: demo", body="x" * MAX_CANDIDATE_BYTES)
    assert brevity_score(huge) == 0.0


def test_unfence_strips_one_surrounding_fence() -> None:
    reply = "```markdown\n---\nname: x\n---\nbody\n```"
    assert unfence_candidate(reply) == "---\nname: x\n---\nbody\n"


def test_unfence_adds_single_trailing_newline_to_plain_text() -> None:
    assert unfence_candidate("  plain text  ") == "plain text\n"


@pytest.mark.property
@given(response=st.text(max_size=300))
def test_score_response_stays_in_unit_interval(response: str) -> None:
    score = score_response(_task(("Includes status=ready", "Includes mutations=none")), response)
    assert 0.0 <= score <= 1.0


@pytest.mark.property
@given(body=st.text(max_size=300))
def test_brevity_score_stays_in_unit_interval(body: str) -> None:
    score = brevity_score(SkillDocument(frontmatter="name: demo", body=body))
    assert 0.0 <= score <= 1.0


@pytest.mark.property
@given(reply=st.text(max_size=300))
def test_unfence_is_idempotent_on_its_own_output(reply: str) -> None:
    once = unfence_candidate(reply)
    assert unfence_candidate(once) == once


@pytest.mark.property
@given(
    body=st.text(
        alphabet=st.characters(codec="utf-8", exclude_characters="\x00"), max_size=300
    ).filter(lambda text: bool(text.strip()))
)
def test_parse_render_round_trip_for_arbitrary_body(body: str) -> None:
    text = f"---\nname: demo\ndescription: d\n---\n{body}"
    doc = _ok(parse_skill_md(text))
    assert doc.render() == text


@pytest.mark.property
@example(prefix="---\nname: demo\ndescription: d\n---\n", surrogate="\ud800", suffix="")
@example(prefix="---\nname: demo\ndescription: d\n---\n", surrogate="\udfff", suffix="tail")
@given(
    prefix=st.text(alphabet=st.characters(codec="utf-8", exclude_characters="\x00"), max_size=80),
    surrogate=st.characters(categories=("Cs",)),
    suffix=st.text(alphabet=st.characters(codec="utf-8", exclude_characters="\x00"), max_size=80),
)
def test_parse_skill_md_rejects_lone_surrogates(prefix: str, surrogate: str, suffix: str) -> None:
    err = _err(parse_skill_md(f"{prefix}{surrogate}{suffix}"))
    assert isinstance(err, SchemaUsageError)
    assert err.exit_code == NormativeExitCode.SCHEMA_USAGE
    assert err.reason_code == "candidate_invalid_utf8"


def test_nul_precedes_lone_surrogate_as_isolation_tamper() -> None:
    err = _err(parse_skill_md("---\nname: demo\n---\n\x00\ud800"))
    assert isinstance(err, IsolationTamperError)
    assert err.exit_code == NormativeExitCode.ISOLATION_TAMPER
    assert err.reason_code == "candidate_contains_nul"


def test_skill_document_rejects_lone_surrogate_fields() -> None:
    with pytest.raises(ValidationError, match="UTF-8"):
        SkillDocument(frontmatter="name: demo", body="bad\ud800body")
    with pytest.raises(ValidationError, match="UTF-8"):
        SkillDocument(frontmatter="name: \ud800", body="ok")


@pytest.mark.parametrize(
    "frontmatter",
    [
        "name: demo\nbad: \x07",
        "name: demo\ndate: 2026-02-31",
        'name: demo\nx: !!int ""',
        'name: demo\nx: !!bool "maybe"',
        'name: demo\nx: !!timestamp "nope"',
        "name: demo\nx: " + ":".join(["1"] * 400) + ".0",
        "name: demo\nx: " + "[" * 2000 + "]" * 2000,
    ],
)
def test_malformed_frontmatter_reader_or_date_errors_return_typed_error(
    frontmatter: str,
) -> None:
    err = _err(parse_skill_md(f"---\n{frontmatter}\n---\nValid body.\n"))
    assert isinstance(err, SchemaUsageError)
    assert err.exit_code == NormativeExitCode.SCHEMA_USAGE
    assert err.reason_code == "skill_frontmatter_incomplete"


@pytest.mark.property
@given(text=st.text(alphabet=st.characters(codec="utf-8"), max_size=200))
def test_make_candidate_sha256_matches_strict_utf8_on_valid_strings(text: str) -> None:
    assert make_candidate_sha256(text) == hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_make_candidate_sha256_accepts_lone_surrogate_without_raising() -> None:
    digest = make_candidate_sha256("bad\ud800candidate")
    assert len(digest) == 64
    assert all(ch in "0123456789abcdef" for ch in digest)
