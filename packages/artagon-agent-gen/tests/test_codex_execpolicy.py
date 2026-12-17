"""Pure domain unit and Hypothesis property tests for rule-gen/v2 Codex execpolicy."""

from __future__ import annotations

import ast
import shlex
from typing import cast

import pytest
from hypothesis import given, strategies as st
from pydantic import TypeAdapter, ValidationError

from artagon_agent_gen.domain.templates.codex_execpolicy import (
    CodexDecision,
    CodexExecPolicyBundle,
    CodexPatternElement,
    CodexPrefixRule,
    RuleSlug,
    combined_codex_decision,
    matched_prefix_for_pattern,
    matches_codex_pattern,
    render_codex_execpolicy,
)

_SAFE_TOKEN_ST = st.from_regex(r"[A-Za-z0-9_./:+=-]{1,12}", fullmatch=True)
_DECISION_ST = st.sampled_from(("allow", "prompt", "forbidden"))
_SLUG_ST = st.from_regex(r"[a-z][a-z0-9]{0,8}(?:[-_][a-z0-9]{1,8}){0,3}", fullmatch=True)


def _sample_rule(
    *,
    comment: str = "",
    pattern: tuple[CodexPatternElement, ...] = ("rm", ("-rf", "-fr")),
    decision: CodexDecision = "forbidden",
    justification: str = "Recursive forced deletion is forbidden.",
    match: tuple[tuple[str, ...], ...] = (("rm", "-rf", "packages/"), ("rm", "-fr", "tmp")),
    not_match: tuple[tuple[str, ...], ...] = (("rm", "tmp.txt"),),
) -> CodexPrefixRule:
    return CodexPrefixRule(
        comment=comment,
        pattern=pattern,
        decision=decision,
        justification=justification,
        match=match,
        not_match=not_match,
    )


def _parse_starlark_calls(rendered: str) -> list[dict[str, object]]:
    tree = ast.parse(rendered, filename="<codex_execpolicy>")
    parsed: list[dict[str, object]] = []
    for stmt in tree.body:
        assert isinstance(stmt, ast.Expr)
        assert isinstance(stmt.value, ast.Call)
        call = stmt.value
        assert isinstance(call.func, ast.Name)
        assert call.func.id == "prefix_rule"
        assert not call.args
        kw: dict[str, object] = {}
        for keyword in call.keywords:
            assert keyword.arg is not None
            kw[keyword.arg] = cast("object", ast.literal_eval(keyword.value))
        parsed.append(kw)
    return parsed


def test_rule_slug_accepts_snake_and_kebab_and_rejects_invalid() -> None:
    adapter = TypeAdapter(RuleSlug)
    for good in ("py_rule_uv_packaging", "ase_rule_exec_policy", "my-rule-1", "a"):
        assert adapter.validate_python(good) == good
    for bad in ("", "Py_rule", "1rule", "rule__double", "rule--double", "rule_", "rule-", "a/b"):
        with pytest.raises(ValidationError):
            _ = adapter.validate_python(bad)


def test_codex_prefix_rule_rejects_empty_and_malformed_inputs() -> None:
    with pytest.raises(ValidationError):
        _ = _sample_rule(pattern=())
    with pytest.raises(ValidationError):
        _ = _sample_rule(pattern=("rm", ()))
    with pytest.raises(ValidationError):
        _ = _sample_rule(pattern=("rm", ("-rf", "-rf")))
    with pytest.raises(ValidationError):
        _ = _sample_rule(match=())
    with pytest.raises(ValidationError):
        _ = _sample_rule(not_match=())
    with pytest.raises(ValidationError):
        _ = _sample_rule(justification="   ")
    with pytest.raises(ValidationError):
        _ = _sample_rule(justification="Line 1\nLine 2")
    with pytest.raises(ValidationError):
        _ = CodexPrefixRule.model_validate(
            {
                "pattern": ["rm", "/Users/alice/bad"],
                "decision": "forbidden",
                "justification": "Bad path.",
                "match": [["rm", "/Users/alice/bad"]],
                "not_match": [["rm", "ok"]],
            }
        )


def test_codex_prefix_rule_rejects_raw_string_as_argv_vector_and_mismatched_vectors() -> None:
    with pytest.raises(ValidationError):
        _ = CodexPrefixRule.model_validate(
            {
                "pattern": ["git", "reset"],
                "decision": "forbidden",
                "justification": "No hard resets.",
                "match": ["git reset"],
                "not_match": [["git", "status"]],
            }
        )
    with pytest.raises(ValidationError):
        _ = _sample_rule(match=(("git", "status"),))
    with pytest.raises(ValidationError):
        _ = _sample_rule(not_match=(("rm", "-rf", "foo"),))
    with pytest.raises(ValidationError):
        _ = _sample_rule(match=(("rm", "-rf", "foo"), ("rm", "-rf", "foo")))


def test_codex_bundle_rejects_empty_rules_and_blank_header() -> None:
    with pytest.raises(ValidationError):
        _ = CodexExecPolicyBundle(slug="py_rule_uv", header="Header", rules=())
    with pytest.raises(ValidationError):
        _ = CodexExecPolicyBundle(slug="py_rule_uv", header="   ", rules=(_sample_rule(),))
    with pytest.raises(ValidationError):
        _ = CodexExecPolicyBundle(
            slug="py_rule_uv",
            header="Header\u2028Break",
            rules=(_sample_rule(),),
        )


def test_render_codex_execpolicy_matches_canonical_starlark_ast_and_shlex_quoting() -> None:
    rule = _sample_rule(
        comment="Forbid destructive rm.\nRequires approval.",
        pattern=("git", "commit", "-m"),
        decision="prompt",
        justification='Quote "test" & shell chars safely.',
        match=(("git", "commit", "-m", "hello; world"), ("git", "commit", "-m", "a'b")),
        not_match=(("git", "status"),),
    )
    bundle = CodexExecPolicyBundle(
        slug="ase_rule_exec_policy",
        header="Header line 1\n\nHeader line 3",
        rules=(rule,),
    )
    rendered = render_codex_execpolicy(bundle)
    assert rendered == render_codex_execpolicy(bundle)
    assert rendered.startswith("# Header line 1\n#\n# Header line 3\n\n# Forbid destructive rm.\n")
    calls = _parse_starlark_calls(rendered)
    assert len(calls) == 1
    kw = calls[0]
    assert kw["pattern"] == ["git", "commit", "-m"]
    assert kw["decision"] == "prompt"
    assert kw["justification"] == 'Quote "test" & shell chars safely.'
    assert kw["match"] == [
        shlex.join(("git", "commit", "-m", "hello; world")),
        shlex.join(("git", "commit", "-m", "a'b")),
    ]
    assert [tuple(shlex.split(item)) for item in cast("list[str]", kw["match"])] == list(rule.match)
    assert kw["not_match"] == ["git status"]


def test_combined_codex_decision_prefers_strictest_overlapping_rule() -> None:
    force_rule = _sample_rule(
        pattern=("git", "push", ("--force", "-f", "--force-with-lease")),
        decision="forbidden",
        justification="No force push.",
        match=(("git", "push", "--force", "origin", "main"),),
        not_match=(("git", "status"),),
    )
    prompt_rule = _sample_rule(
        pattern=("git", ("commit", "push")),
        decision="prompt",
        justification="Ask before push.",
        match=(("git", "push", "origin", "main"),),
        not_match=(("git", "diff"),),
    )
    allow_rule = _sample_rule(
        pattern=("git", "status"),
        decision="allow",
        justification="Status is safe.",
        match=(("git", "status", "--short"),),
        not_match=(("git", "push"),),
    )
    bundle = CodexExecPolicyBundle(
        slug="ase_rule_exec_policy",
        header="Combined test",
        rules=(allow_rule, prompt_rule, force_rule),
    )
    assert matched_prefix_for_pattern(force_rule.pattern, ("git", "push", "-f")) == (
        "git",
        "push",
        "-f",
    )
    assert matches_codex_pattern(prompt_rule.pattern, ("git", "push", "--force", "origin", "main"))
    assert combined_codex_decision((bundle,), ("git", "push", "--force", "origin", "main")) == (
        "forbidden"
    )
    assert combined_codex_decision((bundle,), ("git", "push", "origin", "main")) == "prompt"
    assert combined_codex_decision((bundle,), ("git", "status")) == "allow"
    assert combined_codex_decision((bundle,), ("git", "diff")) is None


@pytest.mark.property
@given(
    slug=_SLUG_ST,
    first=_SAFE_TOKEN_ST,
    alts=st.lists(_SAFE_TOKEN_ST, min_size=1, max_size=3, unique=True),
    extra=_SAFE_TOKEN_ST,
    other_first=_SAFE_TOKEN_ST,
    decision=_DECISION_ST,
)
def test_property_render_codex_execpolicy_always_parses_cleanly(
    slug: str,
    first: str,
    alts: list[str],
    extra: str,
    other_first: str,
    decision: CodexDecision,
) -> None:
    non_matching_first = f"other_{other_first}" if other_first == first else other_first
    pattern: tuple[CodexPatternElement, ...] = (first, tuple(alts))
    rule = CodexPrefixRule(
        pattern=pattern,
        decision=decision,
        justification="Property generated justification.",
        match=((first, alts[0], extra),),
        not_match=((non_matching_first, extra),),
    )
    bundle = CodexExecPolicyBundle(
        slug=slug,
        header="Property test policy",
        rules=(rule,),
    )
    rendered = render_codex_execpolicy(bundle)
    calls = _parse_starlark_calls(rendered)
    assert len(calls) == 1
    assert calls[0]["pattern"] == [first, list(alts)]
    assert calls[0]["decision"] == decision
    assert calls[0]["match"] == [shlex.join((first, alts[0], extra))]
    assert calls[0]["not_match"] == [shlex.join((non_matching_first, extra))]
