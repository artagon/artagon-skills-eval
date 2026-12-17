"""Wave 0 Split A contract: PolicyHook, HookRule.id, and the hook-policy/v1 schema."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from importlib import resources
from typing import Final

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from artagon_agent_gen.domain.collections import JsonValue
from artagon_agent_gen.domain.config import ProjectScope
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses import HarnessId, get_harness_profile
from artagon_agent_gen.domain.hooks import CoreHookEvent, project_hook_bundle
from artagon_agent_gen.domain.hooks.models import HookBundle, HookRule
from artagon_agent_gen.domain.hooks.policy import (
    PolicyHook,
    find_nonlinear_regex_construct,
    policy_hook_not_natively_projectable,
)
from artagon_agent_gen.domain.hooks.trust import mint_operator_trust_context

_EVENT: Final = {"kind": "canonical", "event": "pre_tool_use"}
_POLICY: Final = {"kind": "policy", "reason": "Blocked destructive command", "tools": ["Bash"]}


def _schema() -> dict[str, JsonValue]:
    ref = resources.files("artagon_agent_gen") / "data/schemas/hook-policy.v1.schema.json"
    loaded: dict[str, JsonValue] = json.loads(ref.read_text(encoding="utf-8"))
    return loaded


def _example_ir() -> dict[str, object]:
    """Verbatim rust-hooks-architecture.md section 1.4 example."""
    return {
        "schema_version": "hook-policy/v1",
        "bundle_name": "security-guards",
        "ir_generator_version": "2.2.0",
        "rules": [
            {
                "rule_id": "security-guards-r0",
                "event": {"kind": "canonical", "event": "pre_tool_use"},
                "wire_events": {
                    "claude": "PreToolUse",
                    "codex": "PreToolUse",
                    "copilot": "preToolUse",
                },
                "fail_closed": True,
                "timeout_ms": 2000,
                "matcher": "Bash",
                "policy": {
                    "action": "block",
                    "reason": "Blocked destructive shell command or leaked credential",
                    "tools": ["Bash"],
                    "command_regex": [
                        r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f\b",
                        r"\bgit\s+push\s+--force\b",
                    ],
                    "path_globs": [],
                    "prompt_regex": [],
                    "scan_secrets": True,
                    "scan_hidden_unicode": True,
                    "hidden_unicode_severity": "critical",
                },
            }
        ],
    }


def _rule(**overrides: object) -> dict[str, object]:
    return {"event": _EVENT, "handler": dict(_POLICY), **overrides}


def test_policy_hook_parses_with_defaults() -> None:
    hook = PolicyHook.model_validate({**_POLICY, "command_regex": [r"\brm\s+-rf\b"]})
    assert hook.action == "block"
    assert hook.hidden_unicode_severity == "critical"
    assert hook.scan_secrets is False
    rule = HookRule.model_validate(_rule())
    assert isinstance(rule.handler, PolicyHook)
    assert rule.id is None


@pytest.mark.parametrize(
    "pattern",
    [r"(?=x)", r"a(?!b)", r"(?<=a)b", r"(?<!a)b", r"(a)\1", r"(?P<n>a)(?P=n)", r"(?>a)", r"\k<n>"],
)
def test_policy_hook_rejects_nonlinear_regex(pattern: str) -> None:
    assert find_nonlinear_regex_construct(pattern) is not None
    with pytest.raises(ValidationError, match="non-linear"):
        _ = PolicyHook.model_validate({**_POLICY, "command_regex": [pattern]})
    with pytest.raises(ValidationError, match="non-linear"):
        _ = PolicyHook.model_validate({**_POLICY, "prompt_regex": [pattern]})


@pytest.mark.parametrize("pattern", [r"\\1", r"[(?=]", r"[\]](?:x)", r"(?i)rm\s+-rf", r"\d{2,}"])
def test_policy_hook_accepts_linear_regex(pattern: str) -> None:
    assert find_nonlinear_regex_construct(pattern) is None
    assert PolicyHook.model_validate({**_POLICY, "command_regex": [pattern]}).command_regex


def test_policy_hook_rejects_bad_inputs() -> None:
    with pytest.raises(ValidationError, match="compile"):
        _ = PolicyHook.model_validate({**_POLICY, "command_regex": ["(unclosed"]})
    with pytest.raises(ValidationError, match="at least one predicate"):
        _ = PolicyHook.model_validate({"kind": "policy", "reason": "x"})
    with pytest.raises(ValidationError):
        _ = PolicyHook.model_validate({**_POLICY, "action": "deny"})
    with pytest.raises(ValidationError):
        _ = PolicyHook.model_validate({**_POLICY, "trusted": True})
    assert PolicyHook.model_validate({"kind": "policy", "reason": "x", "scan_secrets": True})


def test_rule_ids_explicit_derived_and_duplicates() -> None:
    bundle = HookBundle.model_validate(
        {"name": "guards", "rules": [_rule(), _rule(id="custom-id"), _rule()]}
    )
    assert bundle.effective_rule_ids() == ("guards-r0", "custom-id", "guards-r2")
    with pytest.raises(ValidationError, match="Duplicate hook rule id"):
        _ = HookBundle.model_validate({"name": "guards", "rules": [_rule(), _rule(id="guards-r0")]})
    with pytest.raises(ValidationError, match="Duplicate hook rule id"):
        _ = HookBundle.model_validate({"name": "g", "rules": [_rule(id="x"), _rule(id="x")]})
    with pytest.raises(ValidationError):
        _ = HookRule.model_validate(_rule(id="Not_Kebab"))
    with pytest.raises(ValidationError, match="Derived policy rule id"):
        _ = HookBundle.model_validate({"name": "a" * 64, "rules": [_rule()]})


def test_policy_hook_never_projects_natively() -> None:
    bundle = HookBundle.model_validate({"name": "guards", "rules": [_rule(matcher="Bash")]})
    trust = mint_operator_trust_context(trust_bundled_hooks=True)
    for harness in (HarnessId.CLAUDE, HarnessId.CODEX, HarnessId.COPILOT):
        with pytest.raises(DomainError) as exc_info:
            _ = project_hook_bundle(
                bundle,
                bundle_sha256=None,
                profile=get_harness_profile(harness),
                scope=ProjectScope(kind="project"),
                trust=trust,
            )
        assert exc_info.value.exit_code is ExitCode.POLICY
    err = policy_hook_not_natively_projectable()
    assert err.reason_code is ReasonCode.POLICY_VIOLATION


def test_schema_is_valid_draft_2020_12_and_accepts_canonical_example() -> None:
    schema = _schema()
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(_example_ir())


def _rule0(doc: dict[str, object]) -> dict[str, object]:
    rules = doc["rules"]
    assert isinstance(rules, list)
    first = rules[0]
    assert isinstance(first, dict)
    return first


def _policy0(doc: dict[str, object]) -> dict[str, object]:
    policy = _rule0(doc)["policy"]
    assert isinstance(policy, dict)
    return policy


_MUTATIONS: Final[dict[str, Callable[[dict[str, object]], None]]] = {
    "version": lambda d: d.update(schema_version="hook-policy/v2"),
    "bundle": lambda d: d.update(bundle_name="Bad Name"),
    "generator": lambda d: d.update(ir_generator_version="latest"),
    "extra-top": lambda d: d.update(trusted=True),
    "too-many": lambda d: d.update(rules=[_rule0(d)] * 257),
    "timeout-low": lambda d: _rule0(d).update(timeout_ms=49),
    "timeout-high": lambda d: _rule0(d).update(timeout_ms=30_001),
    "rule-id": lambda d: _rule0(d).update(rule_id="Bad_Id"),
    "missing-matcher": lambda d: _rule0(d).pop("matcher") and None,
    "event": lambda d: _rule0(d).update(event={"kind": "canonical", "event": "setup"}),
    "wire-target": lambda d: _rule0(d).update(wire_events={"cursor": "PreToolUse"}),
    "action": lambda d: _policy0(d).update(action="deny"),
    "severity": lambda d: _policy0(d).update(hidden_unicode_severity="info"),
    "extra-policy": lambda d: _policy0(d).update(approved=True),
    "control-reason": lambda d: _policy0(d).update(reason="a\nb"),
}


@pytest.mark.parametrize("label", sorted(_MUTATIONS))
def test_schema_rejects_invalid_ir(label: str) -> None:
    doc = copy.deepcopy(_example_ir())
    _MUTATIONS[label](doc)
    assert not Draft202012Validator(_schema()).is_valid(doc)


def test_schema_accepts_null_matcher_and_empty_rules() -> None:
    doc = copy.deepcopy(_example_ir())
    _rule0(doc)["matcher"] = None
    Draft202012Validator(_schema()).validate(doc)
    doc["rules"] = []
    Draft202012Validator(_schema()).validate(doc)


def test_schema_event_enums_match_python_domain() -> None:
    schema = _schema()
    defs = schema["$defs"]
    assert isinstance(defs, dict)
    event_def = defs["event"]
    assert isinstance(event_def, dict)
    variants = event_def["oneOf"]
    assert isinstance(variants, list)
    canonical = variants[0]
    assert isinstance(canonical, dict)
    props = canonical["properties"]
    assert isinstance(props, dict)
    event_prop = props["event"]
    assert isinstance(event_prop, dict)
    assert event_prop["enum"] == [e.value for e in CoreHookEvent]
