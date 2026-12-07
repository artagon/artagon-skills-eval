"""Unit tests for official agentskills.io `skills-ref` spec_adapter and skill-lint CLI."""

from __future__ import annotations

import gc
import json
import time
import tracemalloc
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from types import SimpleNamespace

import pytest
import skills_ref.parser
import skills_ref.validator
from expression import NOTHING, Error, Ok, Some
from rpds import HashTrieMap
from typer.testing import CliRunner

import artagon_eval_skills.spec_adapter as adapter_mod
from artagon_eval_core.domain.errors import ErrEnvelope, NormativeExitCode, SchemaUsageError
from artagon_eval_core.domain.primitives import RedactedStr
from artagon_eval_core.runtime.redact import SecretVault
from artagon_eval_skills.cli.app import app as skill_eval_app
from artagon_eval_skills.cli.lint import app as skill_lint_app
from artagon_eval_skills.spec_adapter import SkillFrontmatter, load_and_validate_spec_tier0

REPO_ROOT = Path(__file__).resolve().parents[3]


def _write_skill(tmp_path: Path, dir_name: str, content: str) -> Path:
    skill_dir = tmp_path / dir_name
    skill_dir.mkdir(parents=True, exist_ok=True)
    _ = (skill_dir / "SKILL.md").write_text(content, encoding="utf-8")
    return skill_dir


def test_load_and_validate_valid_skill_with_bom(tmp_path: Path) -> None:
    skill_dir = _write_skill(
        tmp_path,
        "demo-skill",
        "\ufeff---\n"
        "name: demo-skill\n"
        "description: Validate demo skill frontmatter parsing.\n"
        "license: MIT\n"
        "allowed-tools: Read Grep\n"
        "metadata:\n"
        "  owner: artagon\n"
        "---\n\n"
        "# Demo Skill\n",
    )

    result = load_and_validate_spec_tier0(skill_dir, skill_rel_dir="skills/demo-skill")
    match result:
        case Ok(fm):
            assert isinstance(fm, SkillFrontmatter)
            assert fm.name == "demo-skill"
            assert fm.license == Some("MIT")
            assert fm.compatibility is NOTHING
            assert fm.allowed_tools == ("Read", "Grep")
            assert fm.metadata["owner"] == "artagon"
            assert fm.disable_model_invocation is NOTHING
            assert fm.user_invocable is NOTHING
            assert "# Demo Skill" in fm.body_markdown
        case Error(err):
            raise AssertionError(f"Unexpected error: {err}")


@pytest.mark.parametrize(
    ("extra_lines", "expected_disable", "expected_user_invocable"),
    [
        ("disable-model-invocation: true\n", Some(True), NOTHING),
        ("disable-model-invocation: false\n", Some(False), NOTHING),
        ("user-invocable: false\n", NOTHING, Some(False)),
        ("user-invocable: true\n", NOTHING, Some(True)),
        ('"disable-model-invocation": true\n', Some(True), NOTHING),
        ("'user-invocable': false\n", NOTHING, Some(False)),
        (
            "\"disable-model-invocation\": false # quoted key\n'user-invocable': true\n",
            Some(False),
            Some(True),
        ),
        (
            "disable-model-invocation: true # explicit review skill\nuser-invocable: false\n",
            Some(True),
            Some(False),
        ),
    ],
    ids=[
        "disable-true",
        "disable-false",
        "user-invocable-false",
        "user-invocable-true",
        "double-quoted-key-disable-true",
        "single-quoted-key-invocable-false",
        "both-quoted-keys",
        "both-host-flags",
    ],
)
def test_valid_host_extension_bool_flags_pass_and_project_cleanly(
    tmp_path: Path,
    extra_lines: str,
    expected_disable: object,
    expected_user_invocable: object,
) -> None:
    skill_dir = _write_skill(
        tmp_path,
        "review-demo",
        "---\n"
        "name: review-demo\n"
        "description: Explicit review skill exercising host extension flags.\n"
        "license: Apache-2.0 AND MIT\n"
        "compatibility: Requires Python 3.12+ workspace.\n"
        f"{extra_lines}"
        "metadata:\n"
        "  owner: artagon\n"
        '  version: "2.0.0"\n'
        "---\n\n"
        "# Review Demo\n",
    )

    result = load_and_validate_spec_tier0(skill_dir)
    match result:
        case Ok(fm):
            assert fm.name == "review-demo"
            assert fm.disable_model_invocation == expected_disable
            assert fm.user_invocable == expected_user_invocable
            assert fm.metadata["version"] == "2.0.0"
        case Error(err):
            raise AssertionError(f"Expected valid host flags to pass, got {err}")


def test_indented_root_frontmatter_with_quoted_host_flags_passes(tmp_path: Path) -> None:
    skill_dir = _write_skill(
        tmp_path,
        "indented-demo",
        "---\n"
        "  name: indented-demo\n"
        "  description: Consistently indented mapping accepted by skills-ref.\n"
        '  "disable-model-invocation": true\n'
        "  user-invocable: false\n"
        "---\n\n"
        "# Indented Demo\n",
    )

    result = load_and_validate_spec_tier0(skill_dir)
    match result:
        case Ok(fm):
            assert fm.name == "indented-demo"
            assert fm.disable_model_invocation == Some(True)
            assert fm.user_invocable == Some(False)
        case Error(err):
            raise AssertionError(f"Expected indented frontmatter to pass, got {err}")


@pytest.mark.parametrize(
    "bad_extension_line",
    [
        'disable-model-invocation: "yes"\n',
        "disable-model-invocation: yes\n",
        "disable-model-invocation: True\n",
        "disable-model-invocation: 1\n",
        "disable-model-invocation: 0\n",
        'disable-model-invocation: "true"\n',
        '"disable-model-invocation": "true"\n',
        "disable-model-invocation: 'false'\n",
        "disable-model-invocation: |\n  true\n",
        "disable-model-invocation: >\n  false\n",
        "disable-model-invocation:\n  - true\n",
        'disable-model-invocation: "true"\nmetadata:\n  disable-model-invocation: true\n',
        'user-invocable: "no"\n',
        "user-invocable: 1\n",
        'user-invocable: "false"\n',
    ],
    ids=[
        "disable-quoted-yes",
        "disable-unquoted-yes",
        "disable-capitalized-true",
        "disable-int-one-bool-trap",
        "disable-int-zero-bool-trap",
        "disable-quoted-true",
        "quoted-key-with-quoted-true",
        "disable-single-quoted-false",
        "disable-literal-block-scalar",
        "disable-folded-block-scalar",
        "disable-sequence",
        "nested-metadata-lookalike-does-not-bypass",
        "invocable-quoted-no",
        "invocable-int-one-bool-trap",
        "invocable-quoted-false",
    ],
)
def test_wrong_typed_host_extension_flags_fail_closed(
    tmp_path: Path,
    bad_extension_line: str,
) -> None:
    skill_dir = _write_skill(
        tmp_path,
        "bad-flag-skill",
        f"---\nname: bad-flag-skill\ndescription: Valid description.\n{bad_extension_line}---\nBody\n",
    )

    result = load_and_validate_spec_tier0(skill_dir)
    match result:
        case Error(err):
            assert isinstance(err, SchemaUsageError)
            assert err.reason_code == "agentskills_spec_invalid"
            assert err.exit_code == NormativeExitCode.SCHEMA_USAGE
            assert isinstance(err.message, RedactedStr)
        case Ok(fm):
            raise AssertionError(f"Expected non-bool host flag failure, got {fm}")


def test_python_int_bool_trap_in_parsed_mapping_fails_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Guard against `1 in (True, False)` Python bool-subclass-of-int trap."""
    skill_dir = _write_skill(
        tmp_path,
        "int-trap",
        "---\nname: int-trap\ndescription: Check int vs bool.\ndisable-model-invocation: true\n---\n",
    )

    int_doc = SimpleNamespace(
        data={
            "name": "int-trap",
            "description": "Check int vs bool.",
            "disable-model-invocation": 1,
        }
    )
    monkeypatch.setattr(
        skills_ref.parser,
        "strictyaml",
        SimpleNamespace(load=lambda _s: int_doc, YAMLError=ValueError),
    )
    int_res = load_and_validate_spec_tier0(skill_dir)
    assert int_res.is_error()

    bool_doc = SimpleNamespace(
        data={
            "name": "int-trap",
            "description": "Check int vs bool.",
            "disable-model-invocation": True,
        }
    )
    monkeypatch.setattr(
        skills_ref.parser,
        "strictyaml",
        SimpleNamespace(load=lambda _s: bool_doc, YAMLError=ValueError),
    )
    bool_res = load_and_validate_spec_tier0(skill_dir)
    match bool_res:
        case Ok(fm):
            assert fm.disable_model_invocation == Some(True)
        case Error(err):
            raise AssertionError(f"Expected native bool True to pass, got {err}")


def test_triple_dash_inside_quoted_scalars_comments_and_body_never_truncates(
    tmp_path: Path,
) -> None:
    """M-12: Standalone --- lines only; embedded --- in scalars/comments must not split."""
    skill_dir = _write_skill(
        tmp_path,
        "dash-demo",
        "---\n"
        "name: dash-demo\n"
        'description: "Pipeline stage A --- stage B with quoted delimiter."\n'
        "# --- comment separator that must not terminate frontmatter ---\n"
        "license: 'MIT --- Custom Note'\n"
        "disable-model-invocation: true\n"
        "metadata:\n"
        '  note: "meta --- value"\n'
        "---\n\n"
        "# Heading\n\n---\n\nTrailing section\n",
    )

    result = load_and_validate_spec_tier0(skill_dir)
    match result:
        case Ok(fm):
            assert fm.description == "Pipeline stage A --- stage B with quoted delimiter."
            assert fm.license == Some("MIT --- Custom Note")
            assert fm.disable_model_invocation == Some(True)
            assert fm.metadata["note"] == "meta --- value"
            assert "\n---\n" in fm.body_markdown
        case Error(err):
            raise AssertionError(f"Expected embedded --- in scalar/comment to succeed, got {err}")


def test_escaped_pua_and_adjacent_delimiters_roundtrip_without_sentinel_corruption(
    tmp_path: Path,
) -> None:
    """R2-M-16: Escaped \\uE000/\\uE001 scalars and adjacent --- tokens never collide."""
    skill_dir = _write_skill(
        tmp_path,
        "pua-demo",
        "---\n"
        "name: pua-demo\n"
        'description: "Escaped \\uE000 and \\uE000\\uE000\\uE000 plus \\uE001---\\uE002 and z---q."\n'
        "# --- YAML comment alongside escaped PUA ---\n"
        'license: "Apache-2.0 --- \\uE000 --- MIT"\n'
        "metadata:\n"
        '  pua_only: "\\uE000\\uE001\\uE002\\U0000E000"\n'
        "  literal_pua: '\ue000---\ue001'\n"
        '  guard_edges: "zzqqq---qqqzz and ------"\n'
        "---\n\n"
        "# Body\n\n---\n\nPreserved \ue000 body section\n",
    )

    result = load_and_validate_spec_tier0(skill_dir)
    match result:
        case Ok(fm):
            assert (
                fm.description
                == "Escaped \ue000 and \ue000\ue000\ue000 plus \ue001---\ue002 and z---q."
            )
            assert fm.license == Some("Apache-2.0 --- \ue000 --- MIT")
            assert fm.metadata["pua_only"] == "\ue000\ue001\ue002\ue000"
            assert fm.metadata["literal_pua"] == "\ue000---\ue001"
            assert fm.metadata["guard_edges"] == "zzqqq---qqqzz and ------"
            assert "\n---\n" in fm.body_markdown
            assert "\ue000" in fm.body_markdown
        case Error(err):
            raise AssertionError(f"Expected escaped PUA + --- frontmatter to pass, got {err}")


def _measure_dash_scale_sample(
    tmp_path: Path,
    n_lines: int,
    scrubber: SecretVault,
    seen_inputs: list[str],
) -> tuple[float, int, int, int]:
    skill_name = f"linear-dash-{n_lines}"
    fm_header = (
        f"name: {skill_name}\n"
        'description: "Linear --- guard with \\uE000, \\U0000E000, \\x79\\x71\\x71\\x71\\x71\\x7a, \\x2d\\x2d\\x2d, and yqqqq---."\n'
        f"{'# ---\n' * n_lines}"
        "metadata:\n"
        '  edge: "yqqqq--- and ---qz and yqqqqz and \\x71\\x7a"\n'
    )
    raw_content = f"---\n{fm_header}---\n\n# Linear Body\n\n---\n\nPreserved body section\n"
    skill_dir = _write_skill(tmp_path, skill_name, raw_content)

    best_elapsed = float("inf")
    result = None
    for _ in range(3):
        seen_inputs.clear()
        _ = gc.collect()
        t0 = time.perf_counter()
        result = load_and_validate_spec_tier0(skill_dir, scrubber=scrubber)
        best_elapsed = min(best_elapsed, time.perf_counter() - t0)
    assert seen_inputs == [fm_header]
    inter_len = len(seen_inputs[0])

    tracemalloc.start()
    try:
        mem_result = load_and_validate_spec_tier0(skill_dir, scrubber=scrubber)
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert mem_result == result
    match result:
        case Ok(fm):
            assert (
                fm.description == "Linear --- guard with \ue000, \ue000, yqqqqz, ---, and yqqqq---."
            )
            assert fm.metadata["edge"] == "yqqqq--- and ---qz and yqqqqz and qz"
            assert fm.body_markdown == "# Linear Body\n\n---\n\nPreserved body section"
        case _:
            raise AssertionError(f"Expected large --- frontmatter to succeed, got {result}")

    return best_elapsed, peak_bytes, len(fm_header), inter_len


def test_large_frontmatter_with_thousands_of_triple_dashes_is_linear_time_and_memory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R3-M-10 / R4-M-02: 2,500/5,000/10,000 --- lines parse in O(N) with 1.0x intermediate size."""
    sy_mod: object = getattr(skills_ref.parser, "strictyaml", None)
    assert sy_mod is not None
    orig_load: object = getattr(sy_mod, "load", None)
    assert callable(orig_load)
    seen_inputs: list[str] = []

    def _spy_load(yaml_str: str) -> object:
        seen_inputs.append(yaml_str)
        return orig_load(yaml_str)

    monkeypatch.setattr(sy_mod, "load", _spy_load)
    scrubber = SecretVault(enable_detect_secrets=False)
    warm_dir = _write_skill(
        tmp_path,
        "warm-dash-demo",
        '---\nname: warm-dash-demo\ndescription: "Warm --- parse."\n---\n# Warm\n',
    )
    assert load_and_validate_spec_tier0(warm_dir, scrubber=scrubber).is_ok()

    samples = {
        n: _measure_dash_scale_sample(tmp_path, n, scrubber, seen_inputs)
        for n in (2500, 5000, 10000)
    }
    for n, (elapsed, peak_bytes, header_len, inter_len) in samples.items():
        assert inter_len == header_len, (
            f"Expected 1.0x header for n={n}, got {inter_len}/{header_len}"
        )
        assert elapsed < 1.5, f"Expected sub-1.5s O(N) parse for n={n}, took {elapsed:.3f}s"
        assert peak_bytes < 8 * 1024 * 1024, f"Expected <8 MiB for n={n}, peak was {peak_bytes} B"

    t2500, p2500, _, _ = samples[2500]
    t5000, p5000, _, _ = samples[5000]
    t10000, p10000, _, _ = samples[10000]
    io_buffer_bytes = 1_048_576
    growth_2500 = max(p2500 - io_buffer_bytes, 1)
    growth_5000 = max(p5000 - io_buffer_bytes, 1)
    growth_10000 = max(p10000 - io_buffer_bytes, 1)
    assert 0.8 <= growth_5000 / growth_2500 <= 2.4
    assert 0.8 <= growth_10000 / growth_5000 <= 2.4
    assert 0.8 <= growth_10000 / growth_2500 <= 4.6
    assert t5000 / max(t2500, 1e-4) < 4.0
    assert t10000 / max(t5000, 1e-4) < 4.0
    assert t10000 / max(t2500, 1e-4) < 8.5


def test_embedded_dash_strictyaml_errors_preserve_coordinates_and_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Embedded --- direct StrictYAML path preserves (line, col) and fails closed if missing."""
    scrubber = SecretVault(enable_detect_secrets=False)
    plain_dup = _write_skill(
        tmp_path / "plain",
        "dup-skill",
        "---\nname: dup-skill\n# plain\nname: dup-two\ndescription: ok\n---\n",
    )
    dash_dup = _write_skill(
        tmp_path / "dash",
        "dup-skill",
        "---\nname: dup-skill\n# ---\nname: dup-two\ndescription: ok\n---\n",
    )
    plain_res = load_and_validate_spec_tier0(plain_dup, scrubber=scrubber)
    dash_res = load_and_validate_spec_tier0(dash_dup, scrubber=scrubber)
    match (plain_res, dash_res):
        case (Error(e_plain), Error(e_dash)):
            assert e_dash.reason_code == e_plain.reason_code == "skill_frontmatter_invalid"
            assert e_dash.details == e_plain.details
            assert e_dash.details.get("line") == 4
        case _:
            raise AssertionError(f"Expected matching duplicate-key errors: {plain_res}, {dash_res}")

    ok_dash = _write_skill(
        tmp_path / "missing-sy",
        "dash-ok",
        '---\nname: dash-ok\ndescription: "Valid --- skill."\n---\n',
    )
    monkeypatch.setattr(skills_ref.parser, "strictyaml", None)
    missing_sy_res = load_and_validate_spec_tier0(ok_dash, scrubber=scrubber)
    match missing_sy_res:
        case Error(err):
            assert err.reason_code == "skill_frontmatter_invalid"
            assert err.exit_code == NormativeExitCode.SCHEMA_USAGE
        case Ok(fm):
            raise AssertionError(f"Expected fail-closed error without strictyaml, got {fm}")


@pytest.mark.parametrize(
    "bad_raw",
    [
        "---inline\nname: bad-delim\ndescription: Not standalone.\n---\n",
        "---\nname: bad-delim\ndescription: Unclosed standalone.\n---inline\n",
    ],
    ids=["non-standalone-opening", "non-standalone-closing"],
)
def test_non_standalone_frontmatter_delimiters_fail_closed(tmp_path: Path, bad_raw: str) -> None:
    skill_dir = _write_skill(tmp_path, "bad-delim", bad_raw)
    result = load_and_validate_spec_tier0(skill_dir)
    match result:
        case Error(err):
            assert err.reason_code == "skill_frontmatter_invalid"
            assert err.exit_code == NormativeExitCode.SCHEMA_USAGE
        case Ok(fm):
            raise AssertionError(f"Expected non-standalone delimiter failure, got {fm}")


@pytest.mark.parametrize(
    "comparison_desc",
    [
        "Use when a < b or n > 0 in numeric guards.",
        "a<b and c>d",
        "x<y or m>n",
        'Enforce compact bounds where a<b, k="v", and c>d.',
        "Enforce bounds where x <= 10 and y >= 1.",
        "Measure cold start <100 ms and split >300 LOC modules -> clean shells.",
        "Check qualified ratios where foo:bar < baz and a:b:c < d:e > 0.",
    ],
    ids=[
        "lt-gt-prose",
        "compact-and-comparison",
        "compact-or-comparison",
        "compact-comparison-with-quoted-equality",
        "lte-gte-prose",
        "budget-and-arrow-prose",
        "colon-qualified-prose",
    ],
)
def test_comparison_prose_in_description_passes_xml_guard(
    tmp_path: Path, comparison_desc: str
) -> None:
    skill_dir = _write_skill(
        tmp_path,
        "cmp-skill",
        f"---\nname: cmp-skill\ndescription: '{comparison_desc}'\n---\n# Body\n",
    )
    result = load_and_validate_spec_tier0(skill_dir)
    match result:
        case Ok(fm):
            assert fm.description == comparison_desc
        case Error(err):
            raise AssertionError(f"Expected plain comparison prose to pass, got {err}")


@pytest.mark.parametrize(
    "xml_desc",
    [
        "Contains plain <tag> element.",
        "Contains self-closing <br/> without whitespace.",
        "Contains spaced self-closing <br /> tag.",
        'Contains double-quoted attribute <tag attr="v"> element.',
        "Contains single-quoted self-closing <tag attr='v'/> element.",
        'Contains multi-attribute <a:b:c ns:k="1" other="a > b"/> element.',
        "Contains namespaced <ns:tag> element.",
        "Contains namespaced self-closing <xhtml:hr/> element.",
        "Contains closing </ns:tag> element.",
        "Contains multi-colon XML 1.0 <a:b:c> element.",
        "Contains multi-colon self-closing <a:b:c/> element.",
        "Contains multi-colon closing </a:b:c> element.",
        "Contains leading-colon <:tag/> XML 1.0 Name element.",
        "Contains double-colon <a::b>value</a::b> XML 1.0 Name element.",
        "Contains processing instruction <?pi ...?>.",
        "Contains multi-colon processing instruction <?a:b:c target?>.",
        "Contains <![CDATA[raw text]]> CDATA section.",
        "Contains Unicode tag <\u00fcber>text</\u00fcber>.",
        "Contains Greek self-closing <\u03bb/> tag.",
        "Contains CJK <\u30bf\u30b0>value</\u30bf\u30b0> tag.",
        "Contains <!-- xml comment --> block.",
    ],
    ids=[
        "plain-open-tag",
        "self-closing-no-space",
        "self-closing-with-space",
        "double-quoted-attr-open",
        "single-quoted-attr-self-closing",
        "multi-attr-namespaced-self-closing",
        "namespace-open",
        "namespace-self-closing",
        "namespace-close",
        "multi-colon-open",
        "multi-colon-self-closing",
        "multi-colon-close",
        "leading-colon-self-closing",
        "double-colon-paired",
        "simple-pi",
        "multi-colon-pi",
        "cdata-section",
        "unicode-latin-tag",
        "unicode-greek-self-closing",
        "unicode-cjk-tag",
        "xml-comment",
    ],
)
def test_xml_tags_in_description_fail_closed(tmp_path: Path, xml_desc: str) -> None:
    yaml_desc = "'" + xml_desc.replace("'", "''") + "'"
    skill_dir = _write_skill(
        tmp_path,
        "xml-guard",
        f"---\nname: xml-guard\ndescription: {yaml_desc}\n---\n# Body\n",
    )
    result = load_and_validate_spec_tier0(skill_dir)
    match result:
        case Error(err):
            assert err.reason_code == "agentskills_spec_invalid"
            assert err.details.get("validation_code") == "description_contains_xml"
        case Ok(fm):
            raise AssertionError(f"Expected XML tag {xml_desc!r} to fail closed, got {fm}")


@pytest.mark.parametrize(
    "nested_metadata_block",
    [
        "metadata:\n  nested:\n    inner: value\n",
        "metadata:\n  items:\n    - first\n    - second\n",
    ],
    ids=["nested-mapping-in-metadata", "nested-sequence-in-metadata"],
)
def test_nested_containers_in_metadata_fail_closed_before_str_coercion(
    tmp_path: Path,
    nested_metadata_block: str,
) -> None:
    """M-14: Nested YAML mappings/sequences inside metadata must fail closed."""
    skill_dir = _write_skill(
        tmp_path,
        "nested-meta",
        f"---\nname: nested-meta\ndescription: Valid desc.\n{nested_metadata_block}---\n# Body\n",
    )
    result = load_and_validate_spec_tier0(skill_dir)
    match result:
        case Error(err):
            assert err.reason_code == "agentskills_spec_invalid"
            assert err.details.get("validation_code") == "metadata_non_scalar_value"
            assert isinstance(err.details.get("line"), int)
            assert isinstance(err.details.get("column"), int)
        case Ok(fm):
            raise AssertionError(f"Expected nested metadata container to fail closed, got {fm}")


def test_unicode_skill_name_distinguishes_local_ascii_policy_from_upstream(
    tmp_path: Path,
) -> None:
    """M-15: Unicode lowercase name passes upstream skills-ref but fails with skill_id_ascii_policy."""
    unicode_name = "\u00fcber-skill"
    skill_dir = _write_skill(
        tmp_path,
        unicode_name,
        f"---\nname: {unicode_name}\ndescription: Valid upstream Unicode skill.\n---\n# Body\n",
    )
    upstream_errors = skills_ref.validator.validate_metadata(
        {"name": unicode_name, "description": "Valid upstream Unicode skill."},
        skill_dir=skill_dir,
    )
    assert upstream_errors == []

    result = load_and_validate_spec_tier0(skill_dir)
    match result:
        case Error(err):
            assert err.reason_code == "skill_id_ascii_policy"
            assert err.details.get("validation_code") == "non_ascii_skill_id"
            assert err.exit_code == NormativeExitCode.SCHEMA_USAGE
            assert unicode_name not in str(err.message)
        case Ok(fm):
            raise AssertionError(f"Expected local ASCII SkillId policy rejection, got {fm}")


@pytest.mark.parametrize(
    ("case_id", "raw_doc", "bad_rel_dir", "expect_line_col"),
    [
        (
            "yaml-syntax-error",
            "---\nname: canary-skill\nbad: [CANARY_NON_VAULT_SECRET_98765\n---\n",
            None,
            True,
        ),
        (
            "strictyaml-duplicate-key",
            "---\nname: canary-skill\nname: CANARY_NON_VAULT_SECRET_98765\ndescription: ok\n---\n",
            None,
            True,
        ),
        (
            "strictyaml-flow-map",
            "---\nname: canary-skill\ndescription: ok\nmetadata: {k: CANARY_NON_VAULT_SECRET_98765}\n---\n",
            None,
            True,
        ),
        (
            "strictyaml-duplicate-key-embedded-dash",
            "---\nname: canary-skill\n# ---\nname: CANARY_NON_VAULT_SECRET_98765\ndescription: ok\n---\n",
            None,
            True,
        ),
        (
            "strictyaml-flow-map-embedded-dash",
            '---\nname: canary-skill\ndescription: "a --- b"\nmetadata: {k: CANARY_NON_VAULT_SECRET_98765}\n---\n',
            None,
            True,
        ),
        (
            "unknown-key-canary",
            "---\nname: canary-skill\ndescription: ok\nCANARY_NON_VAULT_SECRET_98765: true\n---\n",
            None,
            False,
        ),
        (
            "invalid-name-canary",
            "---\nname: CANARY_NON_VAULT_SECRET_98765\ndescription: ok\n---\n",
            None,
            False,
        ),
        (
            "bad-host-flag-canary",
            '---\nname: canary-skill\ndescription: ok\ndisable-model-invocation: "CANARY_NON_VAULT_SECRET_98765"\n---\n',
            None,
            True,
        ),
        (
            "model-validation-error-canary",
            "---\nname: canary-skill\ndescription: ok\n---\n",
            "../CANARY_NON_VAULT_SECRET_98765",
            False,
        ),
    ],
)
def test_errors_never_echo_untrusted_input_even_without_vault_registration(
    tmp_path: Path,
    case_id: str,
    raw_doc: str,
    bad_rel_dir: str | None,
    expect_line_col: bool,
) -> None:
    """M-16: Static reason codes + numeric line/col metadata only; zero untrusted echo."""
    canary = "CANARY_NON_VAULT_SECRET_98765"
    scrubber = SecretVault(enable_detect_secrets=False)
    skill_dir = _write_skill(tmp_path / case_id, "canary-skill", raw_doc)

    result = load_and_validate_spec_tier0(
        skill_dir,
        skill_rel_dir=bad_rel_dir,
        scrubber=scrubber,
    )
    match result:
        case Error(err):
            envelope_json = ErrEnvelope.from_eval_error("skill-lint", err).model_dump_json()
            assert canary not in str(err.message)
            assert canary not in envelope_json
            if expect_line_col:
                assert isinstance(err.details.get("line"), int)
                assert isinstance(err.details.get("column"), int)
        case Ok(fm):
            raise AssertionError(f"Expected failure for {case_id}, got {fm}")


@pytest.mark.parametrize(
    "unknown_block",
    [
        "foo-bar: true\n",
        "disable-model-invocation: true\nfoo-bar: true\n",
        "custom_field: anything\n",
    ],
    ids=["unknown-alone", "unknown-alongside-valid-host-flag", "unknown-snake-case"],
)
def test_unknown_frontmatter_keys_fail_closed(tmp_path: Path, unknown_block: str) -> None:
    skill_dir = _write_skill(
        tmp_path,
        "unknown-key-skill",
        f"---\nname: unknown-key-skill\ndescription: Valid desc.\n{unknown_block}---\nBody\n",
    )

    result = load_and_validate_spec_tier0(skill_dir)
    match result:
        case Error(err):
            assert isinstance(err, SchemaUsageError)
            assert err.reason_code == "agentskills_spec_invalid"
            assert err.exit_code == NormativeExitCode.SCHEMA_USAGE
            assert "Unexpected fields in frontmatter" in str(err.message)
        case Ok(fm):
            raise AssertionError(f"Expected unknown frontmatter key to fail closed, got {fm}")


@pytest.mark.parametrize(
    ("dir_name", "frontmatter"),
    [
        ("missing-name", "---\ndescription: Missing required name.\n---\nBody\n"),
        ("missing-desc", "---\nname: missing-desc\n---\nBody\n"),
        ("bad-skill", "---\nname: WRONG_NAME\ndescription: Uppercase name.\n---\nBody\n"),
        ("xml-name", "---\nname: '<xml>'\ndescription: Tag in name.\n---\nBody\n"),
        (
            "xml-desc",
            "---\nname: xml-desc\ndescription: Contains <script>alert(1)</script> XML tag.\n---\nBody\n",
        ),
        (
            "long-desc",
            f"---\nname: long-desc\ndescription: {'x' * 1025}\n---\nBody\n",
        ),
        (
            "bad-tools",
            "---\nname: bad-tools\ndescription: Sequence tools.\nallowed-tools:\n  - Read\n---\nBody\n",
        ),
        (
            "bad-meta",
            "---\nname: bad-meta\ndescription: Scalar metadata.\nmetadata: not-a-map\n---\nBody\n",
        ),
    ],
    ids=[
        "missing-name",
        "missing-description",
        "uppercase-bad-name",
        "xml-tag-in-name",
        "xml-tag-in-description",
        "description-over-1024-chars",
        "non-string-allowed-tools",
        "non-mapping-metadata",
    ],
)
def test_invalid_spec_constraints_return_redacted_schema_usage_error(
    tmp_path: Path,
    dir_name: str,
    frontmatter: str,
) -> None:
    skill_dir = _write_skill(tmp_path, dir_name, frontmatter)

    result = load_and_validate_spec_tier0(skill_dir)
    match result:
        case Error(err):
            assert isinstance(err, SchemaUsageError)
            assert err.exit_code == NormativeExitCode.SCHEMA_USAGE
            assert isinstance(err.message, RedactedStr)
        case Ok(fm):
            raise AssertionError(f"Expected validation failure for {dir_name}, got {fm}")


def test_missing_skill_md_returns_error(tmp_path: Path) -> None:
    result = load_and_validate_spec_tier0(tmp_path)
    assert result.is_error()


def test_repo_bundled_skills_validate_via_cli() -> None:
    runner = CliRunner()
    res = runner.invoke(skill_lint_app, ["--skills-dir", str(REPO_ROOT / "skills")])
    assert res.exit_code == 0, res.output
    payload = json.loads(res.stdout)
    assert payload["ok"] is True
    assert payload["data"]["passed_count"] == 3
    assert set(payload["data"]["validated_skills"]) == {
        "harness-eval",
        "harness-eval-author",
        "harness-eval-trace",
    }

    ver = runner.invoke(skill_eval_app, ["version"])
    assert ver.exit_code == 0
    assert json.loads(ver.stdout)["data"]["package"] == "artagon-eval-skills"

    lint_via_eval = runner.invoke(
        skill_eval_app, ["lint", "--skills-dir", str(REPO_ROOT / "skills")]
    )
    assert lint_via_eval.exit_code == 0
    assert json.loads(lint_via_eval.stdout)["data"]["passed_count"] == 3


def test_skill_lint_error_and_single_skill_branches(tmp_path: Path) -> None:
    runner = CliRunner()

    missing_dir = runner.invoke(skill_lint_app, ["--skills-dir", str(tmp_path / "nope")])
    assert missing_dir.exit_code == int(NormativeExitCode.SCHEMA_USAGE)

    empty_dir = runner.invoke(skill_lint_app, ["--skills-dir", str(tmp_path)])
    assert empty_dir.exit_code == int(NormativeExitCode.SCHEMA_USAGE)

    single = _write_skill(
        tmp_path,
        "single-skill",
        "---\nname: single-skill\ndescription: Single skill test.\ndisable-model-invocation: true\n---\n# Body\n",
    )
    single_ok = runner.invoke(skill_lint_app, ["--skills-dir", str(single)])
    assert single_ok.exit_code == 0
    assert json.loads(single_ok.stdout)["data"]["validated_skills"] == ["single-skill"]

    broken = _write_skill(tmp_path, "broken-yaml", "no frontmatter header here\n")
    broken_res = runner.invoke(skill_lint_app, ["--skills-dir", str(broken)])
    assert broken_res.exit_code == int(NormativeExitCode.SCHEMA_USAGE)


def _route_skill_doc(*, embedded_dash: bool) -> str:
    desc = '"Route check --- embedded."' if embedded_dash else "Route check plain."
    return f"---\nname: shim-skill\ndescription: {desc}\n---\n# Body\n"


class _BrokenMapping(Mapping[str, str]):
    def __getitem__(self, key: str) -> str:
        raise RuntimeError(f"CANARY_SHIM_SECRET_778899:{key}")

    def __iter__(self) -> Iterator[str]:
        raise RuntimeError("CANARY_SHIM_SECRET_778899:iter")

    def __len__(self) -> int:
        return 1


class _CountingDataDoc:
    def __init__(self, payload: object, *, fail_exc: BaseException | None = None) -> None:
        self.reads = 0
        self._payload = payload
        self._fail_exc = fail_exc

    @property
    def data(self) -> object:
        self.reads += 1
        if self._fail_exc is not None:
            raise self._fail_exc
        return self._payload


def _build_malformed_shim(shape: str) -> tuple[object, _CountingDataDoc | None]:
    ok_doc = SimpleNamespace(data={"name": "shim-skill", "description": "ok"})
    bad_meta = {"name": "shim-skill", "description": "ok", "metadata": _BrokenMapping()}
    doc = _CountingDataDoc(None, fail_exc=RuntimeError("CANARY_SHIM_SECRET_778899"))
    table: dict[str, tuple[object, _CountingDataDoc | None]] = {
        "missing-module": (None, None),
        "missing-load": (SimpleNamespace(YAMLError=ValueError), None),
        "non-callable-load": (SimpleNamespace(load="not-callable", YAMLError=ValueError), None),
        "wrong-arity-load": (SimpleNamespace(load=lambda: ok_doc, YAMLError=ValueError), None),
        "missing-yaml-error": (SimpleNamespace(load=lambda _s: ok_doc), None),
        "non-type-yaml-error": (SimpleNamespace(load=lambda _s: ok_doc, YAMLError=object()), None),
        "object-yaml-error": (SimpleNamespace(load=lambda _s: ok_doc, YAMLError=object), None),
        "tuple-yaml-error": (
            SimpleNamespace(load=lambda _s: ok_doc, YAMLError=(ValueError, KeyError)),
            None,
        ),
        "base-exception-yaml-error": (
            SimpleNamespace(load=lambda _s: ok_doc, YAMLError=BaseException),
            None,
        ),
        "sigint-yaml-error": (
            SimpleNamespace(load=lambda _s: ok_doc, YAMLError=KeyboardInterrupt),
            None,
        ),
        "sysexit-yaml-error": (
            SimpleNamespace(load=lambda _s: ok_doc, YAMLError=SystemExit),
            None,
        ),
        "missing-data": (
            SimpleNamespace(load=lambda _s: SimpleNamespace(), YAMLError=ValueError),
            None,
        ),
        "non-map-list-data": (
            SimpleNamespace(load=lambda _s: SimpleNamespace(data=["x"]), YAMLError=ValueError),
            None,
        ),
        "non-str-key-dict-data": (
            SimpleNamespace(load=lambda _s: SimpleNamespace(data={1: "x"}), YAMLError=ValueError),
            None,
        ),
        "raising-metadata-map": (
            SimpleNamespace(load=lambda _s: SimpleNamespace(data=bad_meta), YAMLError=ValueError),
            None,
        ),
        "raising-data-descriptor": (
            SimpleNamespace(load=lambda _s: doc, YAMLError=ValueError),
            doc,
        ),
    }
    return table[shape]


@pytest.mark.parametrize("embedded_dash", [False, True], ids=["sr-parse", "sr-parse-embedded"])
@pytest.mark.parametrize(
    "shape",
    [
        "missing-module",
        "missing-load",
        "non-callable-load",
        "wrong-arity-load",
        "missing-yaml-error",
        "non-type-yaml-error",
        "object-yaml-error",
        "tuple-yaml-error",
        "base-exception-yaml-error",
        "sigint-yaml-error",
        "sysexit-yaml-error",
        "missing-data",
        "non-map-list-data",
        "non-str-key-dict-data",
        "raising-metadata-map",
        "raising-data-descriptor",
    ],
)
def test_r5_m01_malformed_strictyaml_shims_fail_closed_on_both_routes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    embedded_dash: bool,
    shape: str,
) -> None:
    """R5-M-01: Malformed strictyaml shims and non-map/raising .data fail closed on both routes."""
    canary = "CANARY_SHIM_SECRET_778899"
    scrubber = SecretVault(enable_detect_secrets=False)
    skill_dir = _write_skill(tmp_path, "shim-skill", _route_skill_doc(embedded_dash=embedded_dash))
    shim, counting_doc = _build_malformed_shim(shape)
    monkeypatch.setattr(skills_ref.parser, "strictyaml", shim)

    result = load_and_validate_spec_tier0(skill_dir, scrubber=scrubber)
    match result:
        case Error(err):
            assert isinstance(err, SchemaUsageError)
            assert err.reason_code == "skill_frontmatter_invalid"
            assert err.exit_code == NormativeExitCode.SCHEMA_USAGE
            assert canary not in str(err.message)
            assert canary not in ErrEnvelope.from_eval_error("skill-lint", err).model_dump_json()
            if counting_doc is not None:
                assert counting_doc.reads == 1
        case Ok(fm):
            raise AssertionError(f"Expected malformed shim {shape} to fail closed, got {fm}")


@pytest.mark.parametrize("embedded_dash", [False, True], ids=["sr-parse", "sr-parse-embedded"])
def test_r5_m01_data_descriptor_read_once_and_runtime_exceptions_normalized(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    embedded_dash: bool,
) -> None:
    """R5-M-01: .data reads once; ordinary runtime Exceptions normalize with optional coordinates."""
    canary = "CANARY_RUNTIME_LOAD_SECRET_445566"
    scrubber = SecretVault(enable_detect_secrets=False)
    skill_dir = _write_skill(tmp_path, "shim-skill", _route_skill_doc(embedded_dash=embedded_dash))

    valid_doc = _CountingDataDoc({"name": "shim-skill", "description": "Valid check."})
    ok_shim = SimpleNamespace(load=lambda _s: valid_doc, YAMLError=ValueError)
    monkeypatch.setattr(skills_ref.parser, "strictyaml", ok_shim)
    ok_res = load_and_validate_spec_tier0(skill_dir, scrubber=scrubber)
    assert ok_res.is_ok()
    assert valid_doc.reads == 1

    def _raise_plain(_s: str) -> object:
        raise RuntimeError(f"plain runtime failure {canary}")

    monkeypatch.setattr(
        skills_ref.parser,
        "strictyaml",
        SimpleNamespace(load=_raise_plain, YAMLError=ValueError),
    )
    plain_res = load_and_validate_spec_tier0(skill_dir, scrubber=scrubber)
    match plain_res:
        case Error(err):
            assert err.reason_code == "skill_frontmatter_invalid"
            assert err.details.get("line") is None
            assert canary not in str(err.message)
        case Ok(fm):
            raise AssertionError(f"Expected RuntimeError normalization, got {fm}")

    class _MarkedRuntimeError(Exception):
        def __init__(self) -> None:
            super().__init__(f"marked failure {canary}")
            self.problem_mark = SimpleNamespace(line=2, column=4)

    def _raise_marked(_s: str) -> object:
        raise _MarkedRuntimeError

    monkeypatch.setattr(
        skills_ref.parser,
        "strictyaml",
        SimpleNamespace(load=_raise_marked, YAMLError=ValueError),
    )
    marked_res = load_and_validate_spec_tier0(skill_dir, scrubber=scrubber)
    match marked_res:
        case Error(err):
            assert err.reason_code == "skill_frontmatter_invalid"
            assert err.details.get("line") == (4 if embedded_dash else 3)
            assert err.details.get("column") == 5
            assert canary not in str(err.message)
        case Ok(fm):
            raise AssertionError(f"Expected marked Exception normalization, got {fm}")


@pytest.mark.parametrize("embedded_dash", [False, True], ids=["sr-parse", "sr-parse-embedded"])
@pytest.mark.parametrize("fatal_cls", [KeyboardInterrupt, SystemExit], ids=["sigint", "sysexit"])
def test_r5_m01_base_exceptions_never_swallowed_on_either_route(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    embedded_dash: bool,
    fatal_cls: type[BaseException],
) -> None:
    """R5-M-01: KeyboardInterrupt and SystemExit propagate untouched on both routes."""
    scrubber = SecretVault(enable_detect_secrets=False)
    skill_dir = _write_skill(tmp_path, "shim-skill", _route_skill_doc(embedded_dash=embedded_dash))

    fatal_load = fatal_cls("abort")

    def _raise_fatal(_s: str) -> object:
        raise fatal_load

    monkeypatch.setattr(
        skills_ref.parser,
        "strictyaml",
        SimpleNamespace(load=_raise_fatal, YAMLError=ValueError),
    )
    with pytest.raises(fatal_cls) as load_exc_info:
        _ = load_and_validate_spec_tier0(skill_dir, scrubber=scrubber)
    assert load_exc_info.value is fatal_load

    fatal_data = fatal_cls("abort-in-data")
    fatal_doc = _CountingDataDoc(None, fail_exc=fatal_data)
    monkeypatch.setattr(
        skills_ref.parser,
        "strictyaml",
        SimpleNamespace(load=lambda _s: fatal_doc, YAMLError=ValueError),
    )
    with pytest.raises(fatal_cls) as data_exc_info:
        _ = load_and_validate_spec_tier0(skill_dir, scrubber=scrubber)
    assert data_exc_info.value is fatal_data
    assert fatal_doc.reads == 1


class _StatefulStrictYamlShim:
    def __init__(
        self,
        loader: Callable[[str], object],
        *,
        load_exc: BaseException | None = None,
        err_exc: BaseException | None = None,
    ) -> None:
        self.load_reads = 0
        self.err_reads = 0
        self._loader = loader
        self._load_exc = load_exc
        self._err_exc = err_exc

    @property
    def load(self) -> Callable[[str], object]:
        self.load_reads += 1
        if self._load_exc is not None:
            raise self._load_exc
        if self.load_reads > 1:
            raise AssertionError(f"load descriptor read {self.load_reads} times")
        return self._loader

    @property
    def YAMLError(self) -> type[Exception]:
        self.err_reads += 1
        if self._err_exc is not None:
            raise self._err_exc
        if self.err_reads > 1:
            raise AssertionError(f"YAMLError descriptor read {self.err_reads} times")
        return ValueError


class _ExplodingInt(int):
    def __add__(self, _other: object) -> int:
        raise RuntimeError("CANARY_INT_SUBCLASS_SECRET_112233:add")

    def __radd__(self, _other: object) -> int:
        raise RuntimeError("CANARY_INT_SUBCLASS_SECRET_112233:radd")

    def __int__(self) -> int:
        raise RuntimeError("CANARY_INT_SUBCLASS_SECRET_112233:int")

    def __index__(self) -> int:
        raise RuntimeError("CANARY_INT_SUBCLASS_SECRET_112233:index")

    def __repr__(self) -> str:
        raise RuntimeError("CANARY_INT_SUBCLASS_SECRET_112233:repr")


class _FalsyMark:
    def __init__(self, line: object, column: object) -> None:
        self.line = line
        self.column = column

    def __bool__(self) -> bool:
        return False


class _RaisingCoordMark:
    def __init__(self, exc: BaseException) -> None:
        self._exc = exc

    @property
    def line(self) -> int:
        raise self._exc

    @property
    def column(self) -> int:
        return 4


class _MarkedError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        problem_mark: object = None,
        context_mark: object = None,
    ) -> None:
        super().__init__(message)
        self.problem_mark = problem_mark
        self.context_mark = context_mark


def _make_descriptor_exc(kind: str, canary: str) -> Exception:
    mark = SimpleNamespace(line=2, column=4)
    if kind == "unmarked":
        return _MarkedError(f"descriptor failure {canary}")
    if kind == "problem_mark":
        return _MarkedError(f"problem mark {canary}", problem_mark=mark)
    if kind == "context_mark":
        return _MarkedError(f"context mark {canary}", context_mark=mark)
    wrapped = _MarkedError(f"wrapped {canary}")
    wrapped.__context__ = _MarkedError(f"inner mark {canary}", problem_mark=mark)
    return wrapped


@pytest.mark.parametrize("embedded_dash", [False, True], ids=["sr-parse", "sr-parse-embedded"])
def test_imp_m27_stateful_load_descriptor_reads_strictly_once_on_both_routes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    embedded_dash: bool,
) -> None:
    """IMP-M-27 / SOL-M-01: Validated load & YAMLError descriptors read once on both routes."""
    scrubber = SecretVault(enable_detect_secrets=False)
    skill_dir = _write_skill(tmp_path, "shim-skill", _route_skill_doc(embedded_dash=embedded_dash))
    doc = _CountingDataDoc({"name": "shim-skill", "description": "Single read check."})
    seen_payloads: list[str] = []

    def _loader(src: str) -> object:
        seen_payloads.append(src)
        return doc

    shim = _StatefulStrictYamlShim(_loader)
    monkeypatch.setattr(skills_ref.parser, "strictyaml", shim)
    res = load_and_validate_spec_tier0(skill_dir, scrubber=scrubber)
    match res:
        case Ok(fm):
            assert fm.name == "shim-skill"
            assert fm.description == "Single read check."
        case Error(err):
            raise AssertionError(f"Expected stateful single-read shim to succeed, got {err}")
    assert shim.load_reads == 1
    assert shim.err_reads == 1
    assert doc.reads == 1
    assert len(seen_payloads) == 1


@pytest.mark.parametrize("embedded_dash", [False, True], ids=["sr-parse", "sr-parse-embedded"])
@pytest.mark.parametrize("target_attr", ["load", "YAMLError"], ids=["load-desc", "yamlerr-desc"])
@pytest.mark.parametrize(
    "exc_kind",
    ["unmarked", "problem_mark", "context_mark", "chained_context"],
)
def test_imp_m27_raising_load_and_yaml_error_descriptors_preserve_marks_and_redact(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    embedded_dash: bool,
    target_attr: str,
    exc_kind: str,
) -> None:
    """IMP-M-27 / SOL-M-01: Raising load/YAMLError descriptors normalize with coordinates."""
    canary = "CANARY_DESCRIPTOR_SECRET_556677"
    scrubber = SecretVault(enable_detect_secrets=False)
    skill_dir = _write_skill(tmp_path, "shim-skill", _route_skill_doc(embedded_dash=embedded_dash))
    desc_exc = _make_descriptor_exc(exc_kind, canary)
    ok_doc = SimpleNamespace(data={"name": "shim-skill", "description": "ok"})
    shim = _StatefulStrictYamlShim(
        lambda _s: ok_doc,
        load_exc=desc_exc if target_attr == "load" else None,
        err_exc=desc_exc if target_attr == "YAMLError" else None,
    )
    monkeypatch.setattr(skills_ref.parser, "strictyaml", shim)

    res = load_and_validate_spec_tier0(skill_dir, scrubber=scrubber)
    match res:
        case Error(err):
            assert err.reason_code == "skill_frontmatter_invalid"
            assert err.exit_code == NormativeExitCode.SCHEMA_USAGE
            envelope_json = ErrEnvelope.from_eval_error("skill-lint", err).model_dump_json()
            assert canary not in str(err.message)
            assert canary not in envelope_json
            expected: dict[str, object] = {"parse_reason": "frontmatter_parse_error"}
            if exc_kind != "unmarked":
                expected["line"] = 4 if embedded_dash else 3
                expected["column"] = 5
            assert err.details == HashTrieMap(expected)
        case Ok(fm):
            raise AssertionError(f"Expected raising {target_attr} descriptor to fail, got {fm}")
    assert shim.load_reads == 1
    assert shim.err_reads == (0 if target_attr == "load" else 1)


def _make_mark_case_exc(
    mark_case: str,
    canary: str,
    *,
    embedded_dash: bool,
) -> tuple[Exception, dict[str, object]]:
    exp_line = 4 if embedded_dash else 3
    base: dict[str, object] = {"parse_reason": "frontmatter_parse_error"}
    if mark_case == "chained-context-mark":
        outer = _MarkedError(f"outer {canary}")
        outer.__context__ = _MarkedError(
            f"ctx {canary}", context_mark=SimpleNamespace(line=2, column=4)
        )
        return outer, {**base, "line": exp_line, "column": 5}
    cases: dict[str, tuple[object, dict[str, object]]] = {
        "exploding-both": (SimpleNamespace(line=_ExplodingInt(2), column=_ExplodingInt(4)), base),
        "exploding-col-only": (
            SimpleNamespace(line=2, column=_ExplodingInt(4)),
            {**base, "line": exp_line},
        ),
        "exploding-line-only": (
            SimpleNamespace(line=_ExplodingInt(2), column=4),
            {**base, "column": 5},
        ),
        "bool-coords": (SimpleNamespace(line=True, column=False), base),
        "negative-coords": (SimpleNamespace(line=-1, column=-3), base),
        "non-int-coords": (SimpleNamespace(line="2", column=4.5), base),
        "raising-coord-prop": (_RaisingCoordMark(RuntimeError(f"coord {canary}")), base),
        "falsy-mark-object": (_FalsyMark(2, 4), {**base, "line": exp_line, "column": 5}),
    }
    mark, expected = cases[mark_case]
    return _MarkedError(f"mark probe {canary}", problem_mark=mark), expected


@pytest.mark.parametrize("embedded_dash", [False, True], ids=["sr-parse", "sr-parse-embedded"])
@pytest.mark.parametrize(
    "mark_case",
    [
        "exploding-both",
        "exploding-col-only",
        "exploding-line-only",
        "bool-coords",
        "negative-coords",
        "non-int-coords",
        "raising-coord-prop",
        "falsy-mark-object",
        "chained-context-mark",
    ],
)
def test_imp_m27_malformed_and_int_subclass_marks_never_leak_runtime_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    embedded_dash: bool,
    mark_case: str,
) -> None:
    """IMP-M-27 / SOL-M-02: Exotic int-subclass and malformed marks never leak RuntimeError."""
    canary = "CANARY_INT_SUBCLASS_SECRET_112233"
    scrubber = SecretVault(enable_detect_secrets=False)
    skill_dir = _write_skill(tmp_path, "shim-skill", _route_skill_doc(embedded_dash=embedded_dash))
    probe_exc, expected_details = _make_mark_case_exc(
        mark_case, canary, embedded_dash=embedded_dash
    )

    def _raise_probe(_s: str) -> object:
        raise probe_exc

    monkeypatch.setattr(
        skills_ref.parser,
        "strictyaml",
        SimpleNamespace(load=_raise_probe, YAMLError=ValueError),
    )
    res = load_and_validate_spec_tier0(skill_dir, scrubber=scrubber)
    match res:
        case Error(err):
            assert err.reason_code == "skill_frontmatter_invalid"
            assert err.exit_code == NormativeExitCode.SCHEMA_USAGE
            assert err.details == HashTrieMap(expected_details)
            envelope_json = ErrEnvelope.from_eval_error("skill-lint", err).model_dump_json()
            assert canary not in str(err.message)
            assert canary not in envelope_json
        case Ok(fm):
            raise AssertionError(f"Expected normalized SchemaUsageError for {mark_case}, got {fm}")


class _FatalParserProxy:
    def __init__(self, exc: BaseException) -> None:
        self._exc = exc

    @property
    def strictyaml(self) -> object:
        raise self._exc


class _FatalMetaMap(Mapping[str, str]):
    def __init__(self, exc: BaseException) -> None:
        self._exc = exc

    def __getitem__(self, _k: str) -> str:
        raise self._exc

    def __iter__(self) -> Iterator[str]:
        raise self._exc

    def __len__(self) -> int:
        return 1


def _build_fatal_boundary_shim(boundary: str, fatal_inst: BaseException) -> object:
    ok_doc = SimpleNamespace(data={"name": "shim-skill", "description": "ok"})
    meta_doc = SimpleNamespace(
        data={"name": "shim-skill", "description": "ok", "metadata": _FatalMetaMap(fatal_inst)}
    )

    def _raise_with_fatal_mark(_s: str) -> object:
        raise _MarkedError("parse failed", problem_mark=_RaisingCoordMark(fatal_inst))

    def _raise_with_fatal_context(_s: str) -> object:
        raise _HostileFallbackError("parse failed", raise_dunder_context=fatal_inst)

    table: dict[str, object] = {
        "module-lookup": _FatalParserProxy(fatal_inst),
        "load-descriptor": _StatefulStrictYamlShim(lambda _s: ok_doc, load_exc=fatal_inst),
        "yaml-error-descriptor": _StatefulStrictYamlShim(lambda _s: ok_doc, err_exc=fatal_inst),
        "metadata-items": SimpleNamespace(load=lambda _s: meta_doc, YAMLError=ValueError),
        "mark-coordinate": SimpleNamespace(load=_raise_with_fatal_mark, YAMLError=ValueError),
        "dunder-context": SimpleNamespace(load=_raise_with_fatal_context, YAMLError=ValueError),
    }
    return table[boundary]


@pytest.mark.parametrize("embedded_dash", [False, True], ids=["sr-parse", "sr-parse-embedded"])
@pytest.mark.parametrize("fatal_cls", [KeyboardInterrupt, SystemExit], ids=["sigint", "sysexit"])
@pytest.mark.parametrize(
    "boundary",
    [
        "module-lookup",
        "load-descriptor",
        "yaml-error-descriptor",
        "metadata-items",
        "mark-coordinate",
        "dunder-context",
    ],
)
def test_imp_m27_fatal_base_exception_identity_preserved_across_all_boundaries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    embedded_dash: bool,
    fatal_cls: type[BaseException],
    boundary: str,
) -> None:
    """IMP-M-27 / SOL-M-01 / SOL-M-02: Fatal BaseExceptions preserve exact `is` identity."""
    scrubber = SecretVault(enable_detect_secrets=False)
    skill_dir = _write_skill(tmp_path, "shim-skill", _route_skill_doc(embedded_dash=embedded_dash))
    fatal_inst = fatal_cls(f"abort-{boundary}")
    shim_or_proxy = _build_fatal_boundary_shim(boundary, fatal_inst)
    if boundary == "module-lookup":
        monkeypatch.setattr(adapter_mod, "sr_parser", shim_or_proxy)
    else:
        monkeypatch.setattr(skills_ref.parser, "strictyaml", shim_or_proxy)

    with pytest.raises(fatal_cls) as exc_info:
        _ = load_and_validate_spec_tier0(skill_dir, scrubber=scrubber)
    assert exc_info.value is fatal_inst


class _CountingParserProxy:
    def __init__(self, exc: BaseException) -> None:
        self.reads = 0
        self._exc = exc

    @property
    def strictyaml(self) -> object:
        self.reads += 1
        raise self._exc


class _MarkedAttrError(AttributeError):
    def __init__(
        self,
        message: str,
        *,
        problem_mark: object = None,
        context_mark: object = None,
    ) -> None:
        super().__init__(message)
        self.problem_mark = problem_mark
        self.context_mark = context_mark


class _GetAttrMarkedShim:
    YAMLError = ValueError

    def __init__(self, exc: BaseException) -> None:
        self.reads = 0
        self._exc = exc

    def __getattr__(self, _name: str) -> object:
        self.reads += 1
        raise self._exc


class _HostileFallbackError(Exception):
    def __init__(
        self,
        message: str,
        *,
        problem_mark: object = None,
        context_mark: object = None,
        raise_context_mark: BaseException | None = None,
        raise_dunder_context: BaseException | None = None,
    ) -> None:
        super().__init__(message)
        self.problem_mark = problem_mark
        self._context_mark = context_mark
        self._raise_context_mark = raise_context_mark
        self._raise_dunder_context = raise_dunder_context
        self.context_mark_reads = 0
        self.dunder_context_reads = 0

    @property
    def context_mark(self) -> object:
        self.context_mark_reads += 1
        if self._raise_context_mark is not None:
            raise self._raise_context_mark
        return self._context_mark

    @property
    def __context__(self) -> BaseException | None:
        self.dunder_context_reads += 1
        if self._raise_dunder_context is not None:
            raise self._raise_dunder_context
        return None


def _invoke_parse_route_expect_err(
    entry_mode: str,
    *,
    embedded_dash: bool,
    tmp_path: Path,
    scrubber: SecretVault,
    canary: str,
) -> SchemaUsageError:
    fm = (
        'name: shim-skill\ndescription: "Route check --- embedded."\n'
        if embedded_dash
        else "name: shim-skill\ndescription: Route check plain.\n"
    )
    if entry_mode == "tier0":
        skill_dir = _write_skill(tmp_path, "shim-skill", f"---\n{fm}---\n# Body\n")
        res: object = load_and_validate_spec_tier0(skill_dir, scrubber=scrubber)
    elif embedded_dash:
        res = adapter_mod._sr_parse_embedded(fm, scrubber)
    else:
        res = adapter_mod._sr_parse(fm, scrubber)
    match res:
        case Error(err):
            assert isinstance(err, SchemaUsageError)
            assert err.reason_code == "skill_frontmatter_invalid"
            assert err.exit_code == NormativeExitCode.SCHEMA_USAGE
            envelope_json = ErrEnvelope.from_eval_error("skill-lint", err).model_dump_json()
            assert canary not in str(err.message)
            assert canary not in envelope_json
            return err
        case other:
            raise AssertionError(f"Expected Error(SchemaUsageError), got {other!r}")


def _make_r2_m23_attr_exc(
    exc_shape: str, canary: str, *, embedded_dash: bool
) -> tuple[AttributeError, dict[str, object]]:
    base: dict[str, object] = {"parse_reason": "frontmatter_parse_error"}
    zero_pos = {**base, "line": 2 if embedded_dash else 1, "column": 1}
    two_pos = {**base, "line": 4 if embedded_dash else 3, "column": 5}
    plain_marked = AttributeError(f"plain marked {canary}")
    plain_marked.__dict__["problem_mark"] = SimpleNamespace(line=2, column=4)
    chained = AttributeError(f"chained attr {canary}")
    chained.__context__ = _MarkedError(
        f"inner {canary}", problem_mark=SimpleNamespace(line=2, column=4)
    )
    table: dict[str, tuple[AttributeError, dict[str, object]]] = {
        "unmarked": (AttributeError(f"unmarked attr {canary}"), base),
        "subclass-zero-problem": (
            _MarkedAttrError(f"zero {canary}", problem_mark=SimpleNamespace(line=0, column=0)),
            zero_pos,
        ),
        "subclass-context-mark": (
            _MarkedAttrError(f"ctx {canary}", context_mark=SimpleNamespace(line=2, column=4)),
            two_pos,
        ),
        "plain-dict-mark": (plain_marked, two_pos),
        "chained-context": (chained, two_pos),
    }
    return table[exc_shape]


def _install_r2_m23_attr_target(
    monkeypatch: pytest.MonkeyPatch, target: str, exc: AttributeError
) -> Callable[[], None]:
    ok_doc = SimpleNamespace(data={"name": "shim-skill", "description": "ok"})
    if target == "strictyaml":
        proxy = _CountingParserProxy(exc)
        monkeypatch.setattr(adapter_mod, "sr_parser", proxy)
        return lambda: _assert_eq(proxy.reads, 1)
    if target == "getattr-load":
        ga_shim = _GetAttrMarkedShim(exc)
        monkeypatch.setattr(skills_ref.parser, "strictyaml", ga_shim)
        return lambda: _assert_eq(ga_shim.reads, 1)
    if target == "data":
        doc = _CountingDataDoc(None, fail_exc=exc)
        monkeypatch.setattr(
            skills_ref.parser,
            "strictyaml",
            SimpleNamespace(load=lambda _s: doc, YAMLError=ValueError),
        )
        return lambda: _assert_eq(doc.reads, 1)
    shim = _StatefulStrictYamlShim(
        lambda _s: ok_doc,
        load_exc=exc if target == "load" else None,
        err_exc=exc if target == "YAMLError" else None,
    )
    monkeypatch.setattr(skills_ref.parser, "strictyaml", shim)
    exp_err_reads = 0 if target == "load" else 1
    return lambda: _assert_pair((shim.load_reads, shim.err_reads), (1, exp_err_reads))


def _assert_eq(actual: object, expected: object) -> None:
    assert actual == expected


def _assert_pair(actual: tuple[int, int], expected: tuple[int, int]) -> None:
    assert actual == expected


@pytest.mark.parametrize("entry_mode", ["tier0", "direct"], ids=["tier0", "direct-fn"])
@pytest.mark.parametrize("embedded_dash", [False, True], ids=["sr-parse", "sr-parse-embedded"])
@pytest.mark.parametrize(
    "target",
    ["strictyaml", "load", "YAMLError", "data", "getattr-load"],
)
@pytest.mark.parametrize(
    "exc_shape",
    [
        "unmarked",
        "subclass-zero-problem",
        "subclass-context-mark",
        "plain-dict-mark",
        "chained-context",
    ],
)
def test_r2_m23_marked_attribute_error_descriptors_preserve_coords_and_read_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    entry_mode: str,
    embedded_dash: bool,
    target: str,
    exc_shape: str,
) -> None:
    """R2-M-23 / SOL-R2-M-03: Raising AttributeError descriptors read once and keep marks."""
    canary = "CANARY_R2_M23_ATTR_SECRET_889900"
    scrubber = SecretVault(enable_detect_secrets=False)
    attr_exc, expected_details = _make_r2_m23_attr_exc(
        exc_shape, canary, embedded_dash=embedded_dash
    )
    verify_reads = _install_r2_m23_attr_target(monkeypatch, target, attr_exc)

    err = _invoke_parse_route_expect_err(
        entry_mode,
        embedded_dash=embedded_dash,
        tmp_path=tmp_path,
        scrubber=scrubber,
        canary=canary,
    )
    assert err.details == HashTrieMap(expected_details)
    verify_reads()


def _make_r2_m23_precedence_case(
    case_id: str, canary: str, *, embedded_dash: bool
) -> tuple[Exception, dict[str, object], Callable[[], None]]:
    base: dict[str, object] = {"parse_reason": "frontmatter_parse_error"}
    zero_pos = {**base, "line": 2 if embedded_dash else 1, "column": 1}
    two_pos = {**base, "line": 4 if embedded_dash else 3, "column": 5}
    other_inner = _MarkedError(f"inner {canary}", problem_mark=SimpleNamespace(line=8, column=9))
    if case_id == "primary-problem-beats-inner":
        pri = _MarkedError(
            f"pri {canary}",
            problem_mark=SimpleNamespace(line=0, column=0),
            context_mark=SimpleNamespace(line=5, column=6),
        )
        pri.__context__ = other_inner
        return pri, zero_pos, lambda: None
    if case_id == "primary-context-beats-inner":
        pri = _MarkedError(f"pri {canary}", context_mark=SimpleNamespace(line=2, column=4))
        pri.__context__ = other_inner
        return pri, two_pos, lambda: None
    if case_id == "primary-zero-skips-hostile-fallbacks":
        hostile = _HostileFallbackError(
            f"hostile {canary}",
            problem_mark=SimpleNamespace(line=0, column=0),
            raise_context_mark=RuntimeError(f"unused ctx mark {canary}"),
            raise_dunder_context=RuntimeError(f"unused dunder ctx {canary}"),
        )
        return (
            hostile,
            zero_pos,
            lambda: _assert_pair(
                (hostile.context_mark_reads, hostile.dunder_context_reads), (0, 0)
            ),
        )
    if case_id == "primary-context-skips-hostile-dunder-context":
        hostile = _HostileFallbackError(
            f"hostile {canary}",
            context_mark=SimpleNamespace(line=2, column=4),
            raise_dunder_context=RuntimeError(f"unused dunder ctx {canary}"),
        )
        return (
            hostile,
            two_pos,
            lambda: _assert_pair(
                (hostile.context_mark_reads, hostile.dunder_context_reads), (1, 0)
            ),
        )
    hostile = _HostileFallbackError(
        f"unmarked hostile {canary}",
        raise_dunder_context=RuntimeError(f"raising dunder ctx {canary}"),
    )
    return (
        hostile,
        base,
        lambda: _assert_pair((hostile.context_mark_reads, hostile.dunder_context_reads), (1, 1)),
    )


@pytest.mark.parametrize("entry_mode", ["tier0", "direct"], ids=["tier0", "direct-fn"])
@pytest.mark.parametrize("embedded_dash", [False, True], ids=["sr-parse", "sr-parse-embedded"])
@pytest.mark.parametrize(
    "case_id",
    [
        "primary-problem-beats-inner",
        "primary-context-beats-inner",
        "primary-zero-skips-hostile-fallbacks",
        "primary-context-skips-hostile-dunder-context",
        "unmarked-primary-normalizes-raising-dunder-context",
    ],
)
def test_r2_m23_primary_marks_precede_context_and_skip_hostile_fallbacks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    entry_mode: str,
    embedded_dash: bool,
    case_id: str,
) -> None:
    """R2-M-23 / SOL-R2-M-03: Primary marks win and never trigger unused fallback descriptors."""
    canary = "CANARY_R2_M23_PRIMARY_SECRET_334455"
    scrubber = SecretVault(enable_detect_secrets=False)
    exc_to_raise, expected_details, verify_lazy = _make_r2_m23_precedence_case(
        case_id, canary, embedded_dash=embedded_dash
    )

    def _raise_case(_s: str) -> object:
        raise exc_to_raise

    monkeypatch.setattr(
        skills_ref.parser,
        "strictyaml",
        SimpleNamespace(load=_raise_case, YAMLError=ValueError),
    )
    err = _invoke_parse_route_expect_err(
        entry_mode,
        embedded_dash=embedded_dash,
        tmp_path=tmp_path,
        scrubber=scrubber,
        canary=canary,
    )
    assert err.details == HashTrieMap(expected_details)
    verify_lazy()


def _make_r2_m23_chain_case(
    chain_case: str, canary: str, *, embedded_dash: bool
) -> tuple[Exception, dict[str, object]]:
    base: dict[str, object] = {"parse_reason": "frontmatter_parse_error"}
    zero_pos = {**base, "line": 2 if embedded_dash else 1, "column": 1}
    two_pos = {**base, "line": 4 if embedded_dash else 3, "column": 5}
    n0, n1, n2, n3 = (_MarkedError(f"hop-{i} {canary}") for i in range(4))
    n0.__context__, n1.__context__, n2.__context__ = n1, n2, n3
    if chain_case == "hop-2-zero-problem-mark":
        n2.problem_mark = SimpleNamespace(line=0, column=0)
        n3.problem_mark = SimpleNamespace(line=9, column=9)
        return n0, zero_pos
    if chain_case == "hop-2-context-mark":
        n2.context_mark = SimpleNamespace(line=2, column=4)
        return n0, two_pos
    if chain_case == "hop-3-problem-mark":
        n3.problem_mark = SimpleNamespace(line=2, column=4)
        return n0, two_pos
    if chain_case == "self-cycle":
        n0.__context__ = n0
        return n0, base
    if chain_case == "two-node-cycle":
        n1.__context__ = n0
        return n0, base
    if chain_case == "three-node-lasso-cycle":
        n3.__context__ = n1
        return n0, base
    n2.problem_mark = SimpleNamespace(line=2, column=4)
    n2.__context__ = n0
    return n0, two_pos


@pytest.mark.parametrize("entry_mode", ["tier0", "direct"], ids=["tier0", "direct-fn"])
@pytest.mark.parametrize("embedded_dash", [False, True], ids=["sr-parse", "sr-parse-embedded"])
@pytest.mark.parametrize(
    "chain_case",
    [
        "hop-2-zero-problem-mark",
        "hop-2-context-mark",
        "hop-3-problem-mark",
        "self-cycle",
        "two-node-cycle",
        "three-node-lasso-cycle",
        "marked-before-cycle",
    ],
)
def test_r2_m23_multihop_and_cyclic_context_chains_terminate_and_preserve_marks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    entry_mode: str,
    embedded_dash: bool,
    chain_case: str,
) -> None:
    """R2-M-23 / SOL-R2-M-03: 2/3-hop __context__ marks resolve and cycles terminate cleanly."""
    canary = "CANARY_R2_M23_CHAIN_SECRET_667788"
    scrubber = SecretVault(enable_detect_secrets=False)
    chain_exc, expected_details = _make_r2_m23_chain_case(
        chain_case, canary, embedded_dash=embedded_dash
    )

    def _raise_chain(_s: str) -> object:
        raise chain_exc

    monkeypatch.setattr(
        skills_ref.parser,
        "strictyaml",
        SimpleNamespace(load=_raise_chain, YAMLError=ValueError),
    )
    err = _invoke_parse_route_expect_err(
        entry_mode,
        embedded_dash=embedded_dash,
        tmp_path=tmp_path,
        scrubber=scrubber,
        canary=canary,
    )
    assert err.details == HashTrieMap(expected_details)
