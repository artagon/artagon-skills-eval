"""Hypothesis property tests for agentskills.io skills-ref spec_adapter Tier-0 validation."""

from __future__ import annotations

import importlib.util
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from expression import NOTHING, Error, Ok, Some
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import NormativeExitCode, SchemaUsageError
from artagon_eval_core.domain.primitives import RedactedStr
from artagon_eval_core.runtime.redact import SecretVault
from artagon_eval_skills.spec_adapter import SkillFrontmatter, load_and_validate_spec_tier0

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


@pytest.mark.property
@given(
    doc=strat.valid_skill_doc_inputs(),
    skill_rel_dir=st.one_of(st.none(), strat.valid_relative_repo_paths()),
)
def test_valid_generated_skill_md_always_parses_into_exact_frozen_frontmatter(
    doc: strat.SkillDocInput,
    skill_rel_dir: str | None,
) -> None:
    scrubber = SecretVault(enable_detect_secrets=False)
    with tempfile.TemporaryDirectory() as tmp:
        skill_dir = Path(tmp) / doc.name
        skill_dir.mkdir()
        _ = (skill_dir / "SKILL.md").write_text(strat.render_skill_md(doc), encoding="utf-8")

        result = load_and_validate_spec_tier0(
            skill_dir,
            skill_rel_dir=skill_rel_dir,
            scrubber=scrubber,
        )
        match result:
            case Ok(fm):
                assert isinstance(fm, SkillFrontmatter)
                assert fm.name == doc.name
                assert fm.description == doc.description
                assert fm.license == (
                    Some(doc.license_text) if doc.license_text is not None else NOTHING
                )
                assert fm.compatibility == (
                    Some(doc.compatibility) if doc.compatibility is not None else NOTHING
                )
                assert fm.allowed_tools == doc.allowed_tools
                assert fm.metadata == HashTrieMap(dict(doc.metadata))
                assert fm.body_markdown == doc.body
                assert fm.skill_dir == skill_dir
                assert fm.skill_rel_dir == (
                    Some(skill_rel_dir) if skill_rel_dir is not None else NOTHING
                )
                with pytest.raises(ValidationError):
                    fm.name = "mutated"  # type: ignore[misc]
            case Error(err):
                pytest.fail(f"Expected Ok(SkillFrontmatter) for {doc!r}, got Error({err!r})")


@pytest.mark.property
@given(
    doc=strat.valid_skill_doc_inputs(),
    other_dir_name=strat.valid_skill_ids(),
)
def test_mismatched_directory_name_always_returns_schema_usage_error(
    doc: strat.SkillDocInput,
    other_dir_name: str,
) -> None:
    dir_name = other_dir_name if other_dir_name != doc.name else f"{doc.name[:62]}-x"
    if dir_name == doc.name:
        dir_name = "alt-dir-name"
    scrubber = SecretVault(enable_detect_secrets=False)
    with tempfile.TemporaryDirectory() as tmp:
        skill_dir = Path(tmp) / dir_name
        skill_dir.mkdir()
        _ = (skill_dir / "SKILL.md").write_text(strat.render_skill_md(doc), encoding="utf-8")

        result = load_and_validate_spec_tier0(skill_dir, scrubber=scrubber)
        match result:
            case Error(err):
                assert isinstance(err, SchemaUsageError)
                assert err.exit_code == NormativeExitCode.SCHEMA_USAGE
                assert isinstance(err.message, RedactedStr)
                assert err.redacted is True
            case Ok(fm):
                pytest.fail(f"Expected dir mismatch failure for {dir_name!r} vs {doc.name!r}: {fm}")


@pytest.mark.property
@given(
    dir_name=strat.valid_skill_ids(),
    malformed=st.one_of(
        st.text(max_size=80).filter(lambda s: not s.startswith("---")),
        st.text(max_size=60).map(lambda s: f"---\n{s.replace('---', '')}"),
        st.just("---\n- not-a-mapping\n---\nbody\n"),
        st.just("---\nname: only-name\n---\nbody\n"),
        st.just("---\ndescription: missing-name\n---\nbody\n"),
        strat.invalid_skill_ids().map(
            lambda bad: f"---\nname: '{bad.replace(chr(39), '')}'\ndescription: ok\n---\n"
        ),
        st.just("---\nname: valid-name\ndescription: ok\nunknown-extra: nope\n---\n"),
    ),
)
def test_invalid_frontmatter_always_returns_schema_usage_error(
    dir_name: str,
    malformed: str,
) -> None:
    scrubber = SecretVault(enable_detect_secrets=False)
    with tempfile.TemporaryDirectory() as tmp:
        skill_dir = Path(tmp) / dir_name
        skill_dir.mkdir()
        _ = (skill_dir / "SKILL.md").write_text(malformed, encoding="utf-8")

        result = load_and_validate_spec_tier0(skill_dir, scrubber=scrubber)
        match result:
            case Error(err):
                assert isinstance(err, SchemaUsageError)
                assert err.exit_code == NormativeExitCode.SCHEMA_USAGE
                assert isinstance(err.message, RedactedStr)
                assert err.redacted is True
            case Ok(fm):
                pytest.fail(f"Expected SchemaUsageError for malformed content, got {fm!r}")


@pytest.mark.property
@given(
    dir_name=strat.valid_skill_ids(),
    bad_bytes=st.binary(min_size=1, max_size=32).map(lambda b: b"\xff\xfe" + b),
)
def test_invalid_utf8_bytes_always_returns_schema_usage_error(
    dir_name: str,
    bad_bytes: bytes,
) -> None:
    scrubber = SecretVault(enable_detect_secrets=False)
    with tempfile.TemporaryDirectory() as tmp:
        skill_dir = Path(tmp) / dir_name
        skill_dir.mkdir()
        _ = (skill_dir / "SKILL.md").write_bytes(bad_bytes)

        result = load_and_validate_spec_tier0(skill_dir, scrubber=scrubber)
        match result:
            case Error(err):
                assert isinstance(err, SchemaUsageError)
                assert err.reason_code == "skill_md_unreadable"
                assert err.exit_code == NormativeExitCode.SCHEMA_USAGE
                assert isinstance(err.message, RedactedStr)
            case Ok(fm):
                pytest.fail(f"Expected unreadable UTF-8 error, got {fm!r}")


@pytest.mark.property
@given(
    name=strat.valid_skill_ids(),
    excess=st.integers(min_value=1, max_value=200),
    check_compatibility=st.booleans(),
)
def test_overlong_description_or_compatibility_always_returns_schema_usage_error(
    name: str,
    excess: int,
    check_compatibility: bool,
) -> None:
    scrubber = SecretVault(enable_detect_secrets=False)
    if check_compatibility:
        content = (
            f"---\nname: {name}\ndescription: valid desc\n"
            f"compatibility: {'c' * (500 + excess)}\n---\n"
        )
    else:
        content = f"---\nname: {name}\ndescription: {'d' * (1024 + excess)}\n---\n"

    with tempfile.TemporaryDirectory() as tmp:
        skill_dir = Path(tmp) / name
        skill_dir.mkdir()
        _ = (skill_dir / "SKILL.md").write_text(content, encoding="utf-8")

        result = load_and_validate_spec_tier0(skill_dir, scrubber=scrubber)
        match result:
            case Error(err):
                assert isinstance(err, SchemaUsageError)
                assert err.exit_code == NormativeExitCode.SCHEMA_USAGE
                assert isinstance(err.message, RedactedStr)
            case Ok(fm):
                pytest.fail(f"Expected length limit failure, got {fm!r}")


@pytest.mark.property
@given(dir_name=strat.valid_skill_ids())
def test_missing_skill_md_always_returns_schema_usage_error(dir_name: str) -> None:
    scrubber = SecretVault(enable_detect_secrets=False)
    with tempfile.TemporaryDirectory() as tmp:
        skill_dir = Path(tmp) / dir_name
        skill_dir.mkdir()

        result = load_and_validate_spec_tier0(skill_dir, scrubber=scrubber)
        match result:
            case Error(err):
                assert isinstance(err, SchemaUsageError)
                assert err.reason_code == "skill_md_missing"
                assert err.exit_code == NormativeExitCode.SCHEMA_USAGE
                assert isinstance(err.message, RedactedStr)
            case Ok(fm):
                pytest.fail(f"Expected missing SKILL.md error, got {fm!r}")


@pytest.mark.property
@given(
    name=strat.valid_skill_ids(),
    disable_flag=st.one_of(st.none(), st.booleans()),
    invocable_flag=st.one_of(st.none(), st.booleans()),
)
def test_valid_host_bool_extensions_roundtrip_into_frozen_frontmatter(
    name: str,
    disable_flag: bool | None,
    invocable_flag: bool | None,
) -> None:
    scrubber = SecretVault(enable_detect_secrets=False)
    lines = ["---", f"name: {name}", "description: Property check for host boolean flags."]
    if disable_flag is not None:
        lines.append(f"disable-model-invocation: {'true' if disable_flag else 'false'}")
    if invocable_flag is not None:
        lines.append(f"user-invocable: {'true' if invocable_flag else 'false'}")
    lines.extend(["---", "", "# Body"])
    content = "\n".join(lines) + "\n"

    with tempfile.TemporaryDirectory() as tmp:
        skill_dir = Path(tmp) / name
        skill_dir.mkdir()
        _ = (skill_dir / "SKILL.md").write_text(content, encoding="utf-8")

        result = load_and_validate_spec_tier0(skill_dir, scrubber=scrubber)
        match result:
            case Ok(fm):
                assert fm.disable_model_invocation == (
                    Some(disable_flag) if disable_flag is not None else NOTHING
                )
                assert fm.user_invocable == (
                    Some(invocable_flag) if invocable_flag is not None else NOTHING
                )
            case Error(err):
                pytest.fail(f"Expected Ok for host flags ({disable_flag}, {invocable_flag}): {err}")


@pytest.mark.property
@given(
    name=strat.valid_skill_ids(),
    xml_desc=strat.invalid_xml_skill_descriptions(),
)
def test_xml_tags_in_description_always_fail_closed(name: str, xml_desc: str) -> None:
    scrubber = SecretVault(enable_detect_secrets=False)
    doc = strat.SkillDocInput(
        name=name,
        description=xml_desc,
        license_text=None,
        compatibility=None,
        allowed_tools=(),
        metadata=(),
        body="",
        with_bom=False,
    )
    with tempfile.TemporaryDirectory() as tmp:
        skill_dir = Path(tmp) / name
        skill_dir.mkdir()
        _ = (skill_dir / "SKILL.md").write_text(strat.render_skill_md(doc), encoding="utf-8")

        result = load_and_validate_spec_tier0(skill_dir, scrubber=scrubber)
        match result:
            case Error(err):
                assert isinstance(err, SchemaUsageError)
                assert err.reason_code == "agentskills_spec_invalid"
                assert err.details.get("validation_code") == "description_contains_xml"
            case Ok(fm):
                pytest.fail(f"Expected XML description {xml_desc!r} to fail closed, got {fm!r}")


def _yaml_double_quote_escaped_pua(value: str, *, escape_ascii_markers: bool = False) -> str:
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\ue000", "\\uE000")
        .replace("\ue001", "\\U0000E001")
        .replace("\ue002", "\\uE002")
    )
    if escape_ascii_markers:
        escaped = escaped.replace("qz", "\\x71\\x7a").replace("---", "\\x2d\\x2d\\x2d")
    return f'"{escaped}"'


@pytest.mark.property
@given(
    name=strat.valid_skill_ids(),
    tokens=st.lists(
        st.sampled_from(
            (
                "---",
                "----",
                "\ue000",
                "\ue000\ue000\ue000",
                "\ue001",
                "\ue002",
                "qz",
                "y",
                "q",
                "x",
                "z",
                "yqqqqz",
                "yqqqq---",
                "---qz",
                "ok",
            )
        ),
        min_size=1,
        max_size=8,
    ),
    escape_desc=st.booleans(),
    escape_meta=st.booleans(),
    escape_ascii_markers=st.booleans(),
    comment_repeats=st.integers(min_value=1, max_value=32),
)
def test_embedded_delimiters_and_pua_scalars_always_roundtrip_verbatim(
    name: str,
    tokens: list[str],
    escape_desc: bool,
    escape_meta: bool,
    escape_ascii_markers: bool,
    comment_repeats: int,
) -> None:
    """R2-M-16 / R4-M-02: Literal/escaped PUA + ASCII scalars and --- round-trip verbatim."""
    scrubber = SecretVault(enable_detect_secrets=False)
    payload = f"s {' '.join(tokens)} e"
    desc_yaml = (
        _yaml_double_quote_escaped_pua(payload, escape_ascii_markers=escape_ascii_markers)
        if escape_desc
        else f"'{payload.replace(chr(39), chr(39) * 2)}'"
    )
    meta_yaml = (
        _yaml_double_quote_escaped_pua(payload, escape_ascii_markers=escape_ascii_markers)
        if escape_meta
        else f"'{payload.replace(chr(39), chr(39) * 2)}'"
    )
    body = f"# Heading\n\n---\n\n{payload}"
    content = (
        "---\n"
        f"name: {name}\n"
        f"description: {desc_yaml}\n"
        f"{'# ---\n' * comment_repeats}"
        "metadata:\n"
        f"  note: {meta_yaml}\n"
        f"---\n\n{body}\n"
    )
    with tempfile.TemporaryDirectory() as tmp:
        skill_dir = Path(tmp) / name
        skill_dir.mkdir()
        _ = (skill_dir / "SKILL.md").write_text(content, encoding="utf-8")

        result = load_and_validate_spec_tier0(skill_dir, scrubber=scrubber)
        match result:
            case Ok(fm):
                assert fm.description == payload
                assert fm.metadata["note"] == payload
                assert fm.body_markdown == body
            case Error(err):
                pytest.fail(f"Expected lossless round-trip for {payload!r}, got {err!r}")


@pytest.mark.property
@given(
    name=strat.valid_skill_ids(),
    segs=st.lists(
        st.from_regex(r"[A-Za-z_][A-Za-z0-9_.-]{0,6}", fullmatch=True),
        min_size=3,
        max_size=4,
    ),
    tag_shape=st.sampled_from(("open", "self_close", "close")),
)
def test_multi_colon_xml_names_fail_and_colon_comparison_prose_passes(
    name: str,
    segs: list[str],
    tag_shape: str,
) -> None:
    """R2-M-17: Full XML 1.0 multi-colon Names fail closed while colon prose passes."""
    scrubber = SecretVault(enable_detect_secrets=False)
    xml_name = ":".join(segs)
    if tag_shape == "open":
        tag = f"<{xml_name}>"
    elif tag_shape == "self_close":
        tag = f"<{xml_name}/>"
    else:
        tag = f"</{xml_name}>"

    with tempfile.TemporaryDirectory() as tmp:
        bad_dir = Path(tmp) / name
        bad_dir.mkdir()
        _ = (bad_dir / "SKILL.md").write_text(
            f'---\nname: {name}\ndescription: "Guard {tag} check."\n---\n',
            encoding="utf-8",
        )
        bad_res = load_and_validate_spec_tier0(bad_dir, scrubber=scrubber)
        match bad_res:
            case Error(err):
                assert err.details.get("validation_code") == "description_contains_xml"
            case Ok(fm):
                pytest.fail(f"Expected multi-colon XML {tag!r} to fail closed, got {fm!r}")

        prose = f"Use when {xml_name} < {segs[0]} and x <= 10 (<100 ms -> ok)."
        ok_dir = Path(tmp) / "ok" / name
        ok_dir.mkdir(parents=True)
        _ = (ok_dir / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: '{prose}'\n---\n",
            encoding="utf-8",
        )
        ok_res = load_and_validate_spec_tier0(ok_dir, scrubber=scrubber)
        match ok_res:
            case Ok(fm):
                assert fm.description == prose
            case Error(err):
                pytest.fail(f"Expected colon comparison prose {prose!r} to pass, got {err!r}")


@pytest.mark.property
@given(
    name=strat.valid_skill_ids(),
    ident_a=st.from_regex(r"[a-z][a-z0-9_]{0,5}", fullmatch=True),
    ident_b=st.from_regex(r"[a-z][a-z0-9_]{0,5}", fullmatch=True),
    ident_c=st.from_regex(r"[a-z][a-z0-9_]{0,5}", fullmatch=True),
    ident_d=st.from_regex(r"[a-z][a-z0-9_]{0,5}", fullmatch=True),
    conj=st.sampled_from(("and", "or", "when")),
    quote_char=st.sampled_from(('"', "'")),
    self_close=st.booleans(),
)
def test_compact_comparison_pairs_pass_and_quoted_attribute_xml_tags_fail(
    name: str,
    ident_a: str,
    ident_b: str,
    ident_c: str,
    ident_d: str,
    conj: str,
    quote_char: str,
    self_close: bool,
) -> None:
    """R3-L-12: Compact 'a<b and c>d' prose passes while '<tag attr=\"v\">' fails closed."""
    scrubber = SecretVault(enable_detect_secrets=False)
    compact_prose = f"{ident_a}<{ident_b} {conj} {ident_c}>{ident_d}"
    close_tok = "/>" if self_close else ">"
    xml_with_attr = f"Contains <{ident_a} {ident_b}={quote_char}{ident_c}{quote_char}{close_tok}"
    yaml_bad = "'" + xml_with_attr.replace("'", "''") + "'"

    with tempfile.TemporaryDirectory() as tmp:
        ok_dir = Path(tmp) / "ok" / name
        ok_dir.mkdir(parents=True)
        _ = (ok_dir / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: '{compact_prose}'\n---\n",
            encoding="utf-8",
        )
        match load_and_validate_spec_tier0(ok_dir, scrubber=scrubber):
            case Ok(fm):
                assert fm.description == compact_prose
            case Error(err):
                pytest.fail(f"Expected compact comparison {compact_prose!r} to pass, got {err!r}")

        bad_dir = Path(tmp) / "bad" / name
        bad_dir.mkdir(parents=True)
        _ = (bad_dir / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: {yaml_bad}\n---\n",
            encoding="utf-8",
        )
        match load_and_validate_spec_tier0(bad_dir, scrubber=scrubber):
            case Error(err):
                assert err.details.get("validation_code") == "description_contains_xml"
            case Ok(fm):
                pytest.fail(f"Expected attributed XML {xml_with_attr!r} to fail closed, got {fm!r}")
