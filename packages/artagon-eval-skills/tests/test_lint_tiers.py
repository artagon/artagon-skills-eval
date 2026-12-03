"""Property and unit tests for the Tier-0/1/2 skill linter (`artagon_eval_skills.lint`)."""

from __future__ import annotations

import importlib.util
import json
import string
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Final

import pytest
from expression import NOTHING, Error, Ok, Some
from hypothesis import assume, given, strategies as st
from pydantic import ValidationError

from artagon_eval_core.domain.errors import NormativeExitCode, SchemaUsageError
from artagon_eval_core.domain.primitives import RedactedStr, static_redacted_literal
from artagon_eval_core.ports.fakes import FakeSecretScrubberPort
from artagon_eval_core.runtime.redact import SecretVault
from artagon_eval_skills.lint import (
    LintFinding,
    LintOptions,
    LintReport,
    PortabilityBudget,
    SkillLintResult,
    check_plugin_manifests,
    classify_link_target,
    collect_all_plugins_report,
    collect_plugin_report,
    collect_skills_report,
    enforce_lint_report,
    extract_link_targets,
    find_hidden_code_points,
    lint_all_plugins,
    lint_plugin_dir,
    lint_skills_dir,
    secret_hit_lines,
)
from artagon_eval_skills.lint.eval_parity import CONTRACT_V2, suite_issues
from artagon_eval_skills.lint.models import build_report, build_skill_result, make_finding
from artagon_eval_skills.lint.security import (
    BIDI_CODE_POINTS,
    TAG_BLOCK,
    ZERO_WIDTH_CODE_POINTS,
    classify_code_point,
)

if TYPE_CHECKING:
    import strategies as strat
else:
    _STRAT_MOD = "artagon_eval_core_test_strategies"
    if _STRAT_MOD in sys.modules:
        strat = sys.modules[_STRAT_MOD]
    else:
        _strategies_file = (
            Path(__file__).resolve().parents[2] / "artagon-eval-core" / "tests" / "strategies.py"
        )
        _spec = importlib.util.spec_from_file_location(_STRAT_MOD, _strategies_file)
        assert _spec is not None
        assert _spec.loader is not None
        strat = importlib.util.module_from_spec(_spec)
        sys.modules[_STRAT_MOD] = strat
        _spec.loader.exec_module(strat)

_BODY_LINE = 6
_ALNUM = string.ascii_letters + string.digits
_SEGMENTS = st.from_regex(r"[a-z][a-z0-9_-]{0,8}", fullmatch=True)
_HIDDEN_CHARS = st.sampled_from(
    sorted(
        {chr(cp) for cp in BIDI_CODE_POINTS | ZERO_WIDTH_CODE_POINTS}
        | {chr(cp) for cp in (0xE0000, 0xE0001, 0xE0020, 0xE007F, 0x00AD, 0x2061, 0x2064)}
    )
)
_VISIBLE_TEXT = st.text(
    alphabet=st.characters(exclude_categories=("Cf", "Cs", "Cn", "Co")), max_size=120
)
_SYNTHETIC_CANARIES = st.builds(
    lambda prefix, tail: prefix + tail,
    st.sampled_from(("sk-ant-", "ghp_", "AIza")),
    st.text(alphabet=_ALNUM, min_size=24, max_size=40),
)


def _vault() -> SecretVault:
    return SecretVault(enable_detect_secrets=False)


def _write_skill(
    root: Path,
    name: str,
    *,
    body: str = "# Title",
    description: str | None = "Use when testing lint tiers.",
    bom: bool = False,
) -> Path:
    skill_dir = root / name
    skill_dir.mkdir(parents=True)
    lines = ["---", f"name: {name}"]
    if description is not None:
        lines.append(f"description: {description}")
    lines.extend(["---", "", body, ""])
    payload = (b"\xef\xbb\xbf" if bom else b"") + "\n".join(lines).encode("utf-8")
    _ = (skill_dir / "SKILL.md").write_bytes(payload)
    return skill_dir


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text(text, encoding="utf-8")


def _collected(result: object) -> LintReport:
    match result:
        case Ok(report) if isinstance(report, LintReport):
            return report
        case _:
            pytest.fail(f"Expected Ok(LintReport), got {result!r}")


def _failure(result: object) -> SchemaUsageError:
    match result:
        case Error(err) if isinstance(err, SchemaUsageError):
            return err
        case _:
            pytest.fail(f"Expected Error(SchemaUsageError), got {result!r}")


def _findings(report: LintReport) -> tuple[LintFinding, ...]:
    return (*(f for result in report.results for f in result.findings), *report.plugin_findings)


def _rules(report: LintReport) -> set[str]:
    return {finding.rule_id for finding in _findings(report)}


def _result_for(report: LintReport, name: str) -> SkillLintResult:
    return next(result for result in report.results if Path(result.skill_dir).name == name)


def _message(text: str = "static test message") -> RedactedStr:
    return _vault().scrub(text)


# --------------------------------------------------------------------------- Tier 1: Unicode


@pytest.mark.property
@given(
    lines=st.lists(st.text(alphabet=string.printable.replace("\n", ""), max_size=30), min_size=1),
    hidden=_HIDDEN_CHARS,
    data=st.data(),
)
def test_hidden_code_point_is_always_found_at_its_exact_position(
    lines: list[str], hidden: str, data: st.DataObject
) -> None:
    clean = [line.replace("\r", " ").replace("\x0b", " ").replace("\x0c", " ") for line in lines]
    row = data.draw(st.integers(min_value=0, max_value=len(clean) - 1))
    col = data.draw(st.integers(min_value=0, max_value=len(clean[row])))
    assume(not (hidden == "\ufeff" and row == 0 and col == 0))
    clean[row] = clean[row][:col] + hidden + clean[row][col:]

    hits = find_hidden_code_points("\n".join(clean))

    assert len(hits) == 1
    assert (hits[0].line, hits[0].column, hits[0].code_point) == (row + 1, col + 1, ord(hidden))
    assert hits[0].kind == classify_code_point(ord(hidden))


@pytest.mark.property
@given(text=_VISIBLE_TEXT, with_bom=st.booleans())
def test_visible_text_and_a_leading_bom_never_report_hidden_code_points(
    text: str, with_bom: bool
) -> None:
    assert find_hidden_code_points(("\ufeff" if with_bom else "") + text) == ()


@pytest.mark.property
@given(code_point=st.integers(min_value=0, max_value=0x10FFFF))
def test_code_point_classification_covers_the_specified_ranges(code_point: int) -> None:
    kind = classify_code_point(code_point)
    if 0x202A <= code_point <= 0x202E or 0x2066 <= code_point <= 0x2069:
        assert kind == "bidi"
    if 0x200B <= code_point <= 0x200F or code_point == 0xFEFF:
        assert kind in ("bidi", "zero-width")
    if code_point in TAG_BLOCK:
        assert kind == "tag"
    if 0x20 <= code_point < 0x7F:
        assert kind is None


@pytest.mark.property
@given(name=strat.valid_skill_ids(), hidden=_HIDDEN_CHARS)
def test_hidden_unicode_in_skill_md_is_a_tier1_error_and_a_schema_usage_error(
    name: str, hidden: str
) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        skills = Path(tmp) / "skills"
        _ = _write_skill(skills, name, body=f"Reviewed{hidden}payload")

        report = _collected(collect_skills_report(skills, scrubber=_vault()))
        hits = [f for f in _findings(report) if f.rule_id.startswith("hidden-unicode-")]

        assert report.passed is False
        assert len(hits) == 1
        assert (hits[0].tier, hits[0].severity) == ("tier1", "error")
        assert hits[0].rel_path == Some(f"{name}/SKILL.md")
        assert hits[0].line == Some(_BODY_LINE)
        assert hits[0].skill_id == Some(name)
        assert hidden not in hits[0].message
        err = _failure(lint_skills_dir(skills, scrubber=_vault()))
        assert err.reason_code == "skill_lint_failed"
        assert err.exit_code == NormativeExitCode.SCHEMA_USAGE


# --------------------------------------------------------------------------- Tier 1: secrets


@pytest.mark.property
@given(
    name=strat.valid_skill_ids(),
    canary=_SYNTHETIC_CANARIES,
    location=st.sampled_from(
        ("SKILL.md", "references/notes.md", "scripts/run.sh", "assets/sample.txt")
    ),
)
def test_secret_bearing_skill_files_are_flagged_and_never_leak(
    name: str, canary: str, location: str
) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        skills = Path(tmp) / "skills"
        in_skill_md = location == "SKILL.md"
        body = f"Example:\n\napi_value = {canary}" if in_skill_md else "# Title"
        skill_dir = _write_skill(skills, name, body=body)
        if not in_skill_md:
            _write(skill_dir / location, f"value {canary}\n")

        report = _collected(collect_skills_report(skills, scrubber=_vault()))
        hits = [f for f in _findings(report) if f.rule_id == "secret-or-pii-detected"]

        assert len(hits) == 1
        assert (hits[0].tier, hits[0].severity) == ("tier1", "error")
        assert hits[0].rel_path == Some(f"{name}/{location}")
        assert hits[0].line.is_some()
        assert isinstance(hits[0].message, RedactedStr)
        assert canary not in report.model_dump_json()
        err = _failure(lint_skills_dir(skills, scrubber=_vault()))
        assert isinstance(err.message, RedactedStr)
        assert err.redacted is True
        assert canary not in err.model_dump_json()


@pytest.mark.property
@given(
    lines=st.lists(st.text(alphabet=_ALNUM + " ._", max_size=20), min_size=1, max_size=8),
    canary=_SYNTHETIC_CANARIES,
    data=st.data(),
)
def test_secret_hit_lines_locates_exactly_the_secret_bearing_line(
    lines: list[str], canary: str, data: st.DataObject
) -> None:
    row = data.draw(st.integers(min_value=0, max_value=len(lines) - 1))
    dirty = [*lines[:row], f"{lines[row]} {canary}", *lines[row + 1 :]]

    assert secret_hit_lines("\n".join(lines), _vault()) == ()
    assert secret_hit_lines("\n".join(dirty), _vault()) == (row + 1,)


def test_fail_closed_scrubber_flags_content_and_masks_every_message(tmp_path: Path) -> None:
    skills = tmp_path / "skills"
    _ = _write_skill(skills, "masked-skill", body="[missing](references/absent.md)")

    report = _collected(collect_skills_report(skills, scrubber=FakeSecretScrubberPort()))

    assert report.passed is False
    assert {"secret-or-pii-detected", "link-target-missing"} <= _rules(report)
    assert "absent.md" not in report.model_dump_json()


def test_default_vault_detects_a_cloud_access_key_without_echoing_it(tmp_path: Path) -> None:
    canary_value = "AKIA" + "Q7XJ2LMNP4RSTUVW"
    skills = tmp_path / "skills"
    _ = _write_skill(skills, "cloud-skill", body=f"aws_access_key_id = {canary_value}")

    err = _failure(lint_skills_dir(skills))

    assert canary_value not in err.model_dump_json()
    assert err.details.get("error_count") == 1


# --------------------------------------------------------------------------- Tier 0 scenario


@pytest.mark.property
@given(names=st.lists(strat.valid_skill_ids(), min_size=2, max_size=2, unique=True))
def test_bom_prefixed_valid_skill_passes_and_missing_description_is_rejected(
    names: list[str],
) -> None:
    valid_name, invalid_name = names
    with tempfile.TemporaryDirectory() as tmp:
        skills = Path(tmp) / "skills"
        valid_dir = _write_skill(skills, valid_name, bom=True)
        _ = _write_skill(skills, invalid_name, description=None)

        report = _collected(collect_skills_report(skills, scrubber=_vault()))
        valid, invalid = _result_for(report, valid_name), _result_for(report, invalid_name)

        assert (valid.passed, valid.findings, valid.skill_id) == (True, (), Some(valid_name))
        assert invalid.passed is False
        assert [f.tier for f in invalid.findings] == ["tier0"]
        assert invalid.findings[0].severity == "error"
        assert isinstance(invalid.findings[0].message, RedactedStr)
        assert (report.skills_checked, report.passed_count, report.error_count) == (2, 1, 1)
        err = _failure(lint_skills_dir(skills, scrubber=_vault()))
        assert err.exit_code == NormativeExitCode.SCHEMA_USAGE
        assert isinstance(err.message, RedactedStr)
        assert err.redacted is True
        alone = _collected(lint_skills_dir(valid_dir, scrubber=_vault()))
        assert (alone.passed, alone.skills_checked) == (True, 1)


# --------------------------------------------------------------------------- Tier 1: links

# Machine-local fixtures are assembled at runtime so this file holds no literal local path.
_MAC_HOME = "/" + "Users"
_LINUX_HOME = "/" + "home"
_FILE_SCHEME = "file" + "://"
_ORIGIN_REPO = "artagon" + "-scripts"
_HOME_RULES: Final[frozenset[str]] = frozenset({"link-not-relative", "machine-local-home-path"})
_LINK_CASES: Final[tuple[tuple[str, frozenset[str]], ...]] = (
    ("references/{seg}.md", frozenset()),
    ("references/{seg}.md#usage", frozenset()),
    ("references/{seg}-absent.md", frozenset({"link-target-missing"})),
    ("../../{seg}.md", frozenset({"link-escapes-root"})),
    ("/etc/{seg}.md", frozenset({"link-not-relative"})),
    (_MAC_HOME + "/{seg}/notes.md", _HOME_RULES),
    (_LINUX_HOME + "/{seg}/notes.md", _HOME_RULES),
    (_FILE_SCHEME + "/srv/{seg}.md", frozenset({"file-uri"})),
    (
        "../" + _ORIGIN_REPO + "/{seg}.md",
        frozenset({"hardcoded-source-repo-path", "link-outside-skill"}),
    ),
    ("https://example.com/{seg}", frozenset()),
    ("#{seg}", frozenset()),
)


@pytest.mark.property
@given(name=strat.valid_skill_ids(), seg=_SEGMENTS, case=st.sampled_from(_LINK_CASES))
def test_markdown_link_hygiene_reports_exactly_the_expected_rules(
    name: str, seg: str, case: tuple[str, frozenset[str]]
) -> None:
    template, expected = case
    with tempfile.TemporaryDirectory() as tmp:
        skills = Path(tmp) / "skills"
        skill_dir = _write_skill(skills, name, body=f"See [guide]({template.format(seg=seg)}).")
        _write(skill_dir / "references" / f"{seg}.md", "# Guide\n")
        _write(skills / _ORIGIN_REPO / f"{seg}.md", "# Origin\n")

        report = _collected(collect_skills_report(skills, scrubber=_vault()))

        assert _rules(report) == expected
        assert report.passed is (not expected)
        assert all(f.line == Some(_BODY_LINE) for f in _findings(report))


@pytest.mark.property
@given(first=_SEGMENTS, second=_SEGMENTS, scheme=st.sampled_from(("https", "http", "mailto")))
def test_link_target_classification_is_total_and_stable(
    first: str, second: str, scheme: str
) -> None:
    relative = f"{first}/{second}.md"
    assert classify_link_target(f"{relative}#part") == ("relative", relative)
    assert classify_link_target(f"<{relative}>") == ("relative", relative)
    assert classify_link_target(f"{scheme}://{first}/{second}")[0] == "skip"
    assert classify_link_target(f"#{first}")[0] == "skip"
    assert classify_link_target(f"/{relative}")[0] == "absolute"
    assert classify_link_target(f"~/{relative}")[0] == "absolute"
    assert classify_link_target(f"C:\\{first}\\{second}")[0] == "absolute"


def test_links_inside_code_are_ignored_and_reference_definitions_are_checked() -> None:
    markdown = "\n".join(
        (
            "Inline `[x](gone.md)` code.",
            "```",
            "[fenced](also-gone.md)",
            "```",
            "[ref]: references/guide.md",
            "[^1]: A footnote is not a link definition.",
            "![image](assets/logo.png)",
        )
    )
    assert extract_link_targets(markdown) == ((5, "references/guide.md"), (7, "assets/logo.png"))


def test_sibling_skill_link_is_a_warning_that_strict_mode_rejects(tmp_path: Path) -> None:
    skills = tmp_path / "skills"
    _ = _write_skill(skills, "alpha", body="See [beta](../beta/SKILL.md).")
    _ = _write_skill(skills, "beta")

    relaxed = _collected(collect_skills_report(skills, scrubber=_vault()))
    strict = _collected(
        collect_skills_report(skills, options=LintOptions(strict_warnings=True), scrubber=_vault())
    )

    assert _rules(relaxed) == {"link-outside-skill"}
    assert (relaxed.passed, relaxed.warning_count, relaxed.error_count) == (True, 1, 0)
    assert (strict.passed, strict.passed_count) == (False, 1)
    assert (
        _failure(enforce_lint_report(strict, scrubber=_vault())).details.get("warning_count") == 1
    )


# --------------------------------------------------------------------------- Tier 1: hygiene


def test_symlinked_and_non_utf8_files_are_rejected_while_binary_assets_pass(
    tmp_path: Path,
) -> None:
    skills = tmp_path / "skills"
    skill_dir = _write_skill(skills, "hygiene-skill")
    _write(tmp_path / "outside.md", "# Outside\n")
    (skill_dir / "references").mkdir()
    (skill_dir / "references" / "linked.md").symlink_to(tmp_path / "outside.md")
    (skill_dir / "linked-dir").symlink_to(tmp_path)
    _ = (skill_dir / "references" / "latin1.md").write_bytes(b"caf\xe9 \xff\xfe")
    (skill_dir / "assets").mkdir()
    _ = (skill_dir / "assets" / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n\xff\xfe\x00")

    report = _collected(collect_skills_report(skills, scrubber=_vault()))
    by_path = {f.rel_path.to_optional(): f.rule_id for f in _findings(report)}

    assert by_path == {
        "hygiene-skill/references/linked.md": "symlinked-path",
        "hygiene-skill/linked-dir": "symlinked-path",
        "hygiene-skill/references/latin1.md": "non-utf8-text-file",
    }
    assert report.error_count == 3


def test_symlinked_skill_directory_is_rejected(tmp_path: Path) -> None:
    real = _write_skill(tmp_path / "store", "linked-skill")
    skills = tmp_path / "skills"
    skills.mkdir()
    (skills / "linked-skill").symlink_to(real, target_is_directory=True)

    report = _collected(collect_skills_report(skills, scrubber=_vault()))

    assert [(f.rule_id, f.rel_path.to_optional()) for f in _findings(report)] == [
        ("symlinked-path", "linked-skill")
    ]
    assert report.passed is False


def test_budgets_are_configurable_and_only_the_byte_cap_is_an_error(tmp_path: Path) -> None:
    skills = tmp_path / "skills"
    _ = _write_skill(skills, "big-skill", body="\n".join(f"word{i} more" for i in range(12)))
    lines_only = PortabilityBudget(max_skill_md_lines=5, max_body_lines=3, max_words=10)
    tiny_bytes = PortabilityBudget(max_skill_md_bytes=16)

    warned = _collected(
        collect_skills_report(skills, options=LintOptions(budget=lines_only), scrubber=_vault())
    )
    failed = _collected(
        collect_skills_report(skills, options=LintOptions(budget=tiny_bytes), scrubber=_vault())
    )

    assert _rules(warned) == {
        "skill-md-lines-over-budget",
        "skill-md-body-lines-over-budget",
        "skill-md-words-over-budget",
    }
    assert (warned.passed, warned.warning_count) == (True, 3)
    assert _rules(failed) == {"skill-md-bytes-over-budget"}
    assert failed.passed is False
    assert _collected(collect_skills_report(skills, scrubber=_vault())).passed is True


def test_machine_local_windows_paths_are_flagged_without_escape_false_positives(
    tmp_path: Path,
) -> None:
    skills = tmp_path / "skills"
    skill_dir = _write_skill(skills, "win-skill")
    drive_path = "C:" + "\\Users\\dev\\notes.txt"
    _write(skill_dir / "references" / "paths.md", f"Open {drive_path} first.\n")
    _write(skill_dir / "references" / "escaped.yml", 'k: "except OSError as e:\\n    raise"\n')

    report = _collected(collect_skills_report(skills, scrubber=_vault()))

    assert [(f.rule_id, f.rel_path.to_optional()) for f in _findings(report)] == [
        ("machine-local-windows-path", "win-skill/references/paths.md")
    ]


# --------------------------------------------------------------------------- Tier 2: eval suites


@pytest.mark.property
@given(alias=strat.task_split_alias_inputs(), bad=strat.invalid_task_split_strings())
def test_eval_case_splits_accept_every_alias_and_reject_everything_else(
    alias: tuple[str, str], bad: str
) -> None:
    def rules(split: str) -> set[str]:
        doc = {"skill_name": "demo", "evals": [{"id": 1, "split": split}]}
        return {issue[1] for issue in suite_issues("evals.json", doc, "demo")}

    assert rules(alias[0]) == set()
    assert rules(bad) == {"eval-invalid-split"}


@pytest.mark.property
@given(sentinel=strat.sentinel_model_ids(), concrete=strat.valid_model_ids())
def test_eval_yaml_models_warn_only_when_a_concrete_model_is_pinned(
    sentinel: str, concrete: str
) -> None:
    def issues(model: str) -> set[tuple[str, str]]:
        doc = {"skill": "demo", "tasks": ["tasks/*.yaml"], "config": {"judge_model": model}}
        return {(issue[0], issue[1]) for issue in suite_issues("eval.yaml", doc, "demo")}

    assert issues(sentinel) == set()
    assert issues(concrete) == {("warning", "eval-hardcoded-model")}


@pytest.mark.parametrize(
    ("name", "doc", "expected"),
    [
        ("evals.json", {"skill_name": "demo", "evals": []}, {"eval-suite-empty"}),
        ("evals.json", ["not", "a", "mapping"], {"eval-suite-invalid-shape"}),
        ("evals.json", {"skill_name": "other", "evals": [{}]}, {"eval-skill-name-mismatch"}),
        ("evals.json", {"evals": ["not-a-case"]}, {"eval-case-invalid"}),
        (
            "evals.json",
            {"contract_version": "artagon/skill-evals/v9", "evals": [{}]},
            {"eval-contract-unknown"},
        ),
        (
            "execution-evals.json",
            {"contract_version": CONTRACT_V2, "evals": [{"split": "train"}]},
            {"eval-case-missing-split"},
        ),
        (
            "execution-evals.json",
            {"contract_version": CONTRACT_V2, "evals": [{"split": "val", "task_family": "f"}]},
            set(),
        ),
        ("trigger-evals.json", [], {"eval-suite-empty"}),
        ("trigger-evals.json", 7, {"eval-suite-invalid-shape"}),
        ("trigger-evals.json", [{"query": "q", "should_trigger": True}], set()),
        (
            "trigger-evals.json",
            [{"query": " ", "should_trigger": True}],
            {"eval-trigger-row-invalid"},
        ),
        ("trigger-evals.json", [{"query": "q", "should_trigger": 1}], {"eval-trigger-row-invalid"}),
        (
            "trigger-evals.json",
            {
                "contract_version": CONTRACT_V2,
                "triggers": [{"query": "q", "should_trigger": False}],
            },
            {"eval-case-missing-split"},
        ),
        ("eval.yaml", {"skill": "demo", "tasks": []}, {"eval-suite-empty"}),
        (
            "eval.yaml",
            {"skill": "demo", "tasks": ["t"], "config": {"executor": "kimi-cli", "model": "auto"}},
            {"eval-kimi-harness"},
        ),
        ("trigger_tests.yaml", {"skill": "demo"}, {"eval-suite-empty"}),
        (
            "trigger_tests.yaml",
            {"skill": "demo", "should_trigger_prompts": [{"prompt": "p"}]},
            set(),
        ),
    ],
)
def test_eval_suite_structural_hygiene(name: str, doc: object, expected: set[str]) -> None:
    assert {issue[1] for issue in suite_issues(name, doc, "demo")} == expected


def test_eval_suite_files_are_scanned_for_secrets_and_malformed_documents(
    tmp_path: Path,
) -> None:
    leaked = "ghp_" + "Zx9" * 10
    skills = tmp_path / "skills"
    skill_dir = _write_skill(skills, "suite-skill")
    rows = [{"query": f"use token {leaked}", "should_trigger": True}]
    _write(skill_dir / "evals" / "trigger-evals.json", json.dumps(rows, indent=2))
    _write(skill_dir / "evals" / "evals.json", "{not json")
    _write(skill_dir / "evals" / "eval.yaml", "skill: suite-skill\ntasks:\n  - tasks/*.yaml\n")

    report = _collected(collect_skills_report(skills, scrubber=_vault()))
    tier1_only = _collected(
        collect_skills_report(
            skills, options=LintOptions(tiers=("tier0", "tier1")), scrubber=_vault()
        )
    )

    assert _rules(report) == {"eval-raw-secret", "eval-suite-unparseable"}
    assert all(f.tier == "tier2" for f in _findings(report))
    assert leaked not in report.model_dump_json()
    assert (tier1_only.passed, tier1_only.tiers_run) == (True, ("tier0", "tier1"))


# --------------------------------------------------------------------------- Tier 2: manifests


def _write_manifests(plugin: Path, manifests: dict[str, dict[str, object]]) -> None:
    for rel, doc in manifests.items():
        _write(plugin / rel, json.dumps(doc, indent=2))


@pytest.mark.property
@given(
    names=st.lists(_SEGMENTS.filter(lambda seg: "kimi" not in seg), min_size=2, max_size=2),
    versions=st.lists(
        st.from_regex(r"[0-9]\.[0-9]\.[0-9]", fullmatch=True), min_size=2, max_size=2
    ),
)
def test_manifest_parity_findings_appear_exactly_when_name_or_version_differ(
    names: list[str], versions: list[str]
) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        plugin = Path(tmp) / "plugin"
        (plugin / "skills").mkdir(parents=True)
        _write_manifests(
            plugin,
            {
                ".claude-plugin/plugin.json": {
                    "name": names[0],
                    "version": versions[0],
                    "skills": "./skills/",
                },
                ".codex-plugin/plugin.json": {
                    "name": names[1],
                    "version": versions[1],
                    "skills": "skills",
                },
            },
        )

        found = {f.rule_id for f in check_plugin_manifests(plugin, plugin, _vault())}

        expected: set[str] = set()
        if names[0] != names[1]:
            expected.add("manifest-name-mismatch")
        if versions[0] != versions[1]:
            expected.add("manifest-version-mismatch")
        assert found == expected


def test_manifest_hygiene_rejects_kimi_absolute_paths_and_bad_documents(tmp_path: Path) -> None:
    plugin = tmp_path / "plugin"
    (plugin / "skills").mkdir(parents=True)
    _write_manifests(
        plugin,
        {
            ".claude-plugin/plugin.json": {"name": "demo", "version": "1.0.0", "skills": "skills"},
            ".copilot-plugin/plugin.json": {
                "name": "demo",
                "skills": ["../elsewhere", "/opt/skills"],
                "harnesses": ["claude", "kimi"],
                "home": _MAC_HOME + "/dev/plugins",
            },
        },
    )
    _write(plugin / "plugin.json", "[1, 2, 3]")
    _write(plugin / "apm.yml", "name: demo\nversion: 1.0.0\nincludes:\n  - skills\n")

    findings = check_plugin_manifests(plugin, tmp_path, _vault())
    by_manifest: dict[str | None, set[str]] = {}
    for finding in findings:
        by_manifest.setdefault(finding.rel_path.to_optional(), set()).add(finding.rule_id)

    assert by_manifest == {
        "plugin/.copilot-plugin/plugin.json": {
            "manifest-kimi-reference",
            "machine-local-home-path",
            "manifest-version-missing",
            "manifest-path-not-relative",
            "manifest-skills-path-mismatch",
        },
        "plugin/plugin.json": {"manifest-invalid"},
    }
    assert all(f.tier == "tier2" and f.skill_id == NOTHING for f in findings)


def test_plugin_and_all_plugins_runners_cover_single_and_multi_plugin_layouts(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _ = _write_skill(repo / "skills", "root-skill")
    _ = _write_skill(repo / "plugins" / "alpha" / "skills", "alpha-skill")
    _ = _write_skill(repo / "plugins" / "beta" / "skills", "beta-skill", description=None)
    _write(repo / "apm.yml", "name: demo\nversion: 1.0.0\nincludes:\n  - skills\n")
    _write_manifests(
        repo / "plugins" / "alpha",
        {".claude-plugin/plugin.json": {"name": "alpha", "version": "1.0.0", "skills": "missing"}},
    )

    report = _collected(collect_all_plugins_report(repo, scrubber=_vault()))
    alpha = _collected(collect_plugin_report(repo / "plugins" / "alpha", scrubber=_vault()))

    assert [Path(r.skill_dir).name for r in report.results] == [
        "root-skill",
        "alpha-skill",
        "beta-skill",
    ]
    assert (report.skills_checked, report.passed_count, report.passed) == (3, 2, False)
    assert [f.rule_id for f in report.plugin_findings] == ["manifest-skills-path-missing"]
    assert report.plugin_findings[0].rel_path == Some("plugins/alpha/.claude-plugin/plugin.json")
    assert _result_for(report, "beta-skill").findings[0].rel_path == Some(
        "plugins/beta/skills/beta-skill/SKILL.md"
    )
    assert (alpha.skills_checked, alpha.error_count) == (1, 1)
    assert _failure(lint_all_plugins(repo, scrubber=_vault())).reason_code == "skill_lint_failed"
    assert (
        _failure(lint_plugin_dir(repo / "plugins" / "alpha", scrubber=_vault())).details.get(
            "findings_truncated"
        )
        is False
    )
    assert _collected(lint_plugin_dir(repo, scrubber=_vault())).skills_checked == 1


# --------------------------------------------------------------------------- Runner contract


def test_runner_usage_errors_are_typed_and_tier_selection_is_honored(tmp_path: Path) -> None:
    skills = tmp_path / "skills"
    _ = _write_skill(skills, "tiered", body="zero\u200bwidth")
    empty = tmp_path / "empty"
    empty.mkdir()
    tier0 = LintOptions(tiers=("tier0",))

    assert _failure(lint_skills_dir(tmp_path / "absent")).reason_code == "skills_dir_missing"
    assert _failure(lint_skills_dir(empty)).reason_code == "no_skills_found"
    assert _failure(lint_plugin_dir(tmp_path / "absent")).reason_code == "plugin_dir_missing"
    assert _failure(lint_all_plugins(empty)).reason_code == "no_plugins_found"
    only_tier0 = _collected(lint_skills_dir(skills, options=tier0, scrubber=_vault()))
    assert (only_tier0.passed, only_tier0.tiers_run) == (True, ("tier0",))
    assert _failure(lint_skills_dir(skills, scrubber=_vault())).reason_code == "skill_lint_failed"


@pytest.mark.property
@given(
    severities=st.lists(st.sampled_from(("error", "warning")), max_size=6),
    plugin_severities=st.lists(st.sampled_from(("error", "warning")), max_size=3),
    strict=st.booleans(),
)
def test_report_counters_and_pass_verdict_always_follow_the_findings(
    severities: list[str], plugin_severities: list[str], strict: bool
) -> None:
    def finding(severity: str) -> LintFinding:
        return LintFinding(tier="tier1", severity=severity, rule_id="rule", message=_message())

    options = LintOptions(strict_warnings=strict)
    results = tuple(
        build_skill_result(Some("demo"), "demo", (finding(sev),), strict_warnings=strict)
        for sev in severities
    )
    report = build_report("root", options, results, tuple(map(finding, plugin_severities)))
    everything = [*severities, *plugin_severities]
    errors, warnings = everything.count("error"), everything.count("warning")

    assert (report.error_count, report.warning_count) == (errors, warnings)
    assert report.skills_checked == len(severities)
    assert report.passed is (errors == 0 and not (strict and warnings > 0))
    assert report.passed_count == sum(1 for result in results if result.passed)
    match enforce_lint_report(report, scrubber=_vault()):
        case Ok(same):
            assert report.passed
            assert same is report
        case Error(err):
            assert not report.passed
            assert err.details.get("error_count") == errors


@pytest.mark.property
@given(line=st.integers(max_value=0), rel_path=strat.invalid_relative_repo_paths())
def test_make_finding_degrades_unrepresentable_locations_to_nothing(
    line: int, rel_path: str
) -> None:
    built = make_finding(
        tier="tier1",
        severity="warning",
        rule_id="rule",
        message=static_redacted_literal("static"),
        rel_path=rel_path,
        line=line,
    )
    assert (built.rel_path, built.line) == (NOTHING, NOTHING)


def test_lint_models_are_frozen_strict_and_reject_inconsistent_state() -> None:
    finding = LintFinding(tier="tier1", severity="error", rule_id="rule", message=_message())
    result = build_skill_result(Some("demo"), "demo", (finding,), strict_warnings=False)

    with pytest.raises(ValidationError):
        finding.rule_id = "mutated"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        _ = LintFinding(tier="tier1", severity="error", rule_id="rule", message="raw text")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        _ = LintFinding(tier="tier9", severity="error", rule_id="rule", message=_message())  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        _ = LintFinding.model_validate(
            {"tier": "tier1", "severity": "error", "rule_id": "r", "message": _message(), "x": 1}
        )
    with pytest.raises(ValidationError):
        _ = SkillLintResult(skill_id=NOTHING, skill_dir="demo", passed=True, findings=(finding,))
    with pytest.raises(ValidationError):
        _ = LintReport(
            target_root="root",
            tiers_run=("tier1",),
            skills_checked=1,
            passed_count=1,
            error_count=0,
            warning_count=0,
            results=(result,),
            passed=True,
        )
    with pytest.raises(ValidationError):
        _ = LintOptions(tiers=())
    with pytest.raises(ValidationError):
        _ = LintOptions(tiers=("tier1", "tier1"))
    with pytest.raises(ValidationError):
        _ = PortabilityBudget(max_words=0)
    with pytest.raises(ValidationError):
        _ = PortabilityBudget(max_body_lines=True)  # type: ignore[arg-type]
