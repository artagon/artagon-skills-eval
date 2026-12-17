"""Split A: hook-policy/v1 IR builder, policy routing rewrite, and standalone compilation."""

from __future__ import annotations

import json
from importlib import resources
from typing import Final

import pytest
from jsonschema import Draft202012Validator

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.hooks.models import HookBundle
from artagon_agent_gen.domain.hooks.policy_ir import (
    build_policy_ir,
    has_policy_rules,
    policy_deadline_ms,
    policy_harness_timeout_sec,
)
from artagon_agent_gen.domain.hooks.policy_routing import PolicyRouting
from artagon_agent_gen.domain.hooks.trust import mint_operator_trust_context
from artagon_agent_gen.shell.hooks.compiler import compile_hook_bundle
from artagon_agent_gen.shell.hooks.policy_ir import compile_policy_ir, render_policy_ir

TRUST: Final = mint_operator_trust_context(trust_bundled_hooks=True)
_EVENT: Final = {"kind": "canonical", "event": "pre_tool_use"}


def _policy(**extra: object) -> dict[str, object]:
    return {
        "kind": "policy",
        "reason": "Blocked destructive shell command",
        "tools": ["Bash"],
        "command_regex": [r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f\b"],
        "scan_secrets": True,
        **extra,
    }


def _bundle(
    *, fail_closed: bool = False, extra_rules: tuple[dict[str, object], ...] = ()
) -> HookBundle:
    return HookBundle.model_validate(
        {
            "name": "security-guards",
            "rules": [
                {
                    "event": _EVENT,
                    "matcher": "Bash",
                    "handler": _policy(),
                    "fail_closed": fail_closed,
                },
                *extra_rules,
            ],
        }
    )


def _schema_validator() -> Draft202012Validator:
    ref = resources.files("artagon_agent_gen") / "data/schemas/hook-policy.v1.schema.json"
    return Draft202012Validator(json.loads(ref.read_text(encoding="utf-8")))


def test_ir_builder_matches_schema_and_section_1_4_shape() -> None:
    ir = build_policy_ir(_bundle(fail_closed=True), generator_version="2.1.0")
    assert ir is not None
    _schema_validator().validate(ir)
    rule = ir["rules"][0]
    assert rule["rule_id"] == "security-guards-r0"
    assert rule["event"] == {"kind": "canonical", "event": "pre_tool_use"}
    assert rule["wire_events"]["claude"] == "PreToolUse"
    assert rule["wire_events"]["copilot"] == "preToolUse"
    assert rule["fail_closed"] is True
    assert rule["timeout_ms"] == 4750
    assert rule["matcher"] == "Bash"
    assert set(rule["policy"]) == {
        "action", "reason", "tools", "command_regex", "path_globs", "prompt_regex",
        "scan_secrets", "scan_hidden_unicode", "hidden_unicode_severity",
    }  # fmt: skip
    assert "trusted" not in json.dumps(ir)


def test_ir_omits_non_policy_rules_and_is_none_without_policy() -> None:
    command_rule = {"event": _EVENT, "handler": {"kind": "command", "command": "echo"}}
    mixed = _bundle(extra_rules=(command_rule,))
    ir = build_policy_ir(mixed, generator_version="2.1.0")
    assert ir is not None
    assert len(ir["rules"]) == 1
    plain = HookBundle.model_validate({"name": "plain", "rules": [command_rule]})
    assert not has_policy_rules(plain)
    assert build_policy_ir(plain, generator_version="2.1.0") is None
    assert compile_policy_ir(plain) is None


def test_ir_render_is_deterministic_ascii_lf_and_pinnable() -> None:
    bundle = _bundle()
    first = compile_policy_ir(bundle)
    second = compile_policy_ir(_bundle())
    assert first is not None
    assert second is not None
    assert first.content == second.content
    assert first.sha256 == second.sha256
    assert first.content.endswith(b"\n")
    assert b"\r" not in first.content
    assert render_policy_ir({"reason": "caf\u00e9 \U0001f600"}) == (
        b'{\n  "reason": "caf\\u00e9 \\ud83d\\ude00"\n}\n'
    )
    assert json.loads(first.content)["schema_version"] == "hook-policy/v1"


def test_policy_timeouts() -> None:
    bundle = _bundle(extra_rules=({"event": _EVENT, "handler": _policy(), "timeout_sec": 30},))
    assert policy_harness_timeout_sec(bundle.rules[0]) == 5
    assert policy_deadline_ms(bundle.rules[1]) == 29_750
    too_long = _bundle(extra_rules=({"event": _EVENT, "handler": _policy(), "timeout_sec": 31},))
    with pytest.raises(DomainError) as exc_info:
        _ = build_policy_ir(too_long, generator_version="2.1.0")
    assert exc_info.value.exit_code is ExitCode.VALIDATION


def test_claude_http_route_emits_per_rule_url_bearer_and_on_failure() -> None:
    result = compile_hook_bundle(
        _bundle(fail_closed=True),
        targets=[HarnessId.CLAUDE],
        trust=TRUST,
        routing=PolicyRouting(port=47_000),
    )
    assert result.policy_ir is not None
    doc = json.loads(result.artifacts[0].content)
    handler = doc["hooks"]["PreToolUse"][0]["hooks"][0]
    assert handler == {
        "type": "http",
        "url": "https://127.0.0.1:47000/v1/claude/PreToolUse/security-guards-r0",
        "allowedEnvVars": ["AGENT_GEN_HOOK_TOKEN"],
        "headers": {"Authorization": "Bearer ${AGENT_GEN_HOOK_TOKEN}"},
        "onFailure": "block",
        "timeout": 5,
    }
    assert doc["hooks"]["PreToolUse"][0]["matcher"] == "Bash"
    loopback = compile_hook_bundle(
        _bundle(),
        targets=[HarnessId.CLAUDE],
        trust=TRUST,
        routing=PolicyRouting(allow_loopback_http=True),
    )
    lb_handler = json.loads(loopback.artifacts[0].content)["hooks"]["PreToolUse"][0]["hooks"][0]
    assert lb_handler["url"].startswith("http://127.0.0.1:8735/")
    assert "onFailure" not in lb_handler


def test_http_mode_rejects_non_claude_targets() -> None:
    with pytest.raises(DomainError) as exc_info:
        _ = compile_hook_bundle(
            _bundle(), targets=[HarnessId.CODEX], trust=TRUST, routing=PolicyRouting()
        )
    assert exc_info.value.reason_code is ReasonCode.POLICY_VIOLATION


def test_dispatch_route_preserves_v2_fail_closed_parity() -> None:
    routing = PolicyRouting(mode="dispatch")
    result = compile_hook_bundle(
        _bundle(),
        targets=[HarnessId.CLAUDE, HarnessId.CODEX, HarnessId.COPILOT, HarnessId.KIMI],
        trust=TRUST,
        routing=routing,
    )
    codex = next(a for a in result.artifacts if a.target is HarnessId.CODEX)
    command = json.loads(codex.content)["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    assert command == (
        "agent-gen-hook-dispatch --harness codex --event PreToolUse"
        " --rule-id security-guards-r0 --deadline-ms 4750"
    )
    closed = compile_hook_bundle(
        _bundle(fail_closed=True), targets=[HarnessId.CLAUDE], trust=TRUST, routing=routing
    )
    claude_cmd = json.loads(closed.artifacts[0].content)["hooks"]["PreToolUse"][0]["hooks"][0]
    assert claude_cmd["command"].startswith("sh -c ")
    assert "--fail-closed" in claude_cmd["command"]
    assert "exit 2" in claude_cmd["command"]
    for harness in (HarnessId.CODEX, HarnessId.COPILOT, HarnessId.KIMI, HarnessId.GROK):
        with pytest.raises(DomainError) as exc_info:
            _ = compile_hook_bundle(
                _bundle(fail_closed=True), targets=[harness], trust=TRUST, routing=routing
            )
        assert exc_info.value.reason_code is ReasonCode.FAIL_CLOSED_UNSUPPORTED
        assert exc_info.value.exit_code is ExitCode.POLICY


def test_without_routing_policy_rules_still_fail_closed() -> None:
    with pytest.raises(DomainError) as exc_info:
        _ = compile_hook_bundle(_bundle(), targets=[HarnessId.CLAUDE], trust=TRUST)
    assert exc_info.value.reason_code is ReasonCode.POLICY_VIOLATION


def test_routing_rejects_bad_port() -> None:
    for port in (0, 65_536, True):
        with pytest.raises(ValueError, match="port"):
            _ = PolicyRouting(port=port)
