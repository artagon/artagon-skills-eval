"""Subscription CLI LM engine: billing refusal, sentinels, budget, latch, redaction, argv."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from expression import NOTHING, Error, Ok, Some
from hypothesis import given, strategies as st

from artagon_eval_core.domain.billing import METERED_BILLING_ENV_VARS, is_forbidden_subscription_arg
from artagon_eval_core.domain.errors import NormativeExitCode, SchemaUsageError
from artagon_eval_core.domain.primitives import MODEL_SENTINELS, static_redacted_literal
from artagon_eval_core.ports.effects import SubprocessResult
from artagon_eval_core.runtime.latch import CampaignAbortLatch
from artagon_eval_core.runtime.redact import SecretVault
from artagon_eval_dspy.lm_engine import (
    LM_CLI_PROFILES,
    LmEngineConfig,
    SubscriptionCliLm,
    build_lm_argv,
    normalize_model_token,
    open_subscription_lm,
)

CWD = Path("/repo/scratch/skill-eval/camp-1")


def _open(
    kit: SimpleNamespace,
    sub: object,
    *,
    max_launches: int = 5,
    env: dict[str, str] | None = None,
    config: LmEngineConfig | None = None,
    latch: CampaignAbortLatch | None = None,
) -> SubscriptionCliLm:
    opened = open_subscription_lm(
        subprocess=sub,
        scrubber=SecretVault((kit.SECRET,)),
        ambient_env=env if env is not None else kit.clean_env(),
        config=config or LmEngineConfig(harness="claude", cwd=CWD),
        max_cli_launches=max_launches,
        latch=latch,
    )
    assert isinstance(opened, Ok)
    return opened.ok


@pytest.mark.parametrize("var", METERED_BILLING_ENV_VARS)
def test_every_metered_env_var_refused_with_exit_4(kit: SimpleNamespace, var: str) -> None:
    sub = kit.ScriptedSubprocess()
    opened = open_subscription_lm(
        subprocess=sub,
        scrubber=SecretVault(),
        ambient_env={**kit.clean_env(), var: "value"},
        config=LmEngineConfig(harness="claude", cwd=CWD),
        max_cli_launches=3,
    )
    assert isinstance(opened, Error)
    assert opened.error.exit_code == NormativeExitCode.BILLING_GUARD
    assert sub.requests == []


def test_metered_var_count_is_31() -> None:
    assert len(METERED_BILLING_ENV_VARS) == 31


def test_child_env_drops_non_passthrough_vars(kit: SimpleNamespace) -> None:
    lm = _open(kit, kit.ScriptedSubprocess(), env={**kit.clean_env(), "HOME": "/home/x"})
    assert "HOME" not in lm.env
    assert lm.env["PATH"] == "/usr/bin:/bin"


@pytest.mark.parametrize("raw", [None, "", "default", "auto", " AUTO ", "Default"])
def test_model_sentinels_normalize_to_nothing(raw: str | None) -> None:
    assert normalize_model_token(raw) == Ok(NOTHING)


@pytest.mark.property
@given(
    st.sampled_from(sorted(MODEL_SENTINELS)),
    st.text(alphabet=" \t", max_size=3),
    st.booleans(),
)
def test_sentinel_casing_and_padding_property(token: str, pad: str, upper: bool) -> None:
    raw = f"{pad}{token.upper() if upper else token}{pad}"
    assert normalize_model_token(raw) == Ok(NOTHING)


def test_concrete_model_is_kept_and_forwarded() -> None:
    assert normalize_model_token(" claude-opus-5-5 ") == Ok(Some("claude-opus-5-5"))
    config = LmEngineConfig(harness="claude", cwd=CWD, model=Some("claude-opus-5-5"))
    built = build_lm_argv(config, "hello")
    assert isinstance(built, Ok)
    argv, _ = built.ok
    assert argv[argv.index("--model") + 1] == "claude-opus-5-5"


def test_no_model_flag_without_model() -> None:
    built = build_lm_argv(LmEngineConfig(harness="claude", cwd=CWD), "hello")
    assert isinstance(built, Ok)
    argv, stdin = built.ok
    assert "--model" not in argv
    assert stdin == Some("hello")
    assert "hello" not in argv


def test_codex_reads_prompt_from_stdin_and_copilot_from_flag() -> None:
    codex = build_lm_argv(LmEngineConfig(harness="codex", cwd=CWD), "hi")
    copilot = build_lm_argv(LmEngineConfig(harness="copilot", cwd=CWD), "hi")
    assert isinstance(codex, Ok)
    assert isinstance(copilot, Ok)
    assert codex.ok[0][-1] == "-"
    assert codex.ok[1] == Some("hi")
    assert copilot.ok[0][-2:] == ("-p", "hi")
    assert copilot.ok[1] == NOTHING


def test_effort_forwarded_only_where_supported() -> None:
    claude = build_lm_argv(LmEngineConfig(harness="claude", cwd=CWD, effort=Some("high")), "x")
    codex = build_lm_argv(LmEngineConfig(harness="codex", cwd=CWD, effort=Some("high")), "x")
    assert isinstance(claude, Ok)
    assert isinstance(codex, Ok)
    assert claude.ok[0][claude.ok[0].index("--effort") + 1] == "high"
    assert "high" not in codex.ok[0]


def test_agy_uses_tool_free_agent_and_suppresses_duplicate_effort() -> None:
    built = build_lm_argv(
        LmEngineConfig(harness="agy", cwd=CWD, model=Some("gemini-3-high"), effort=Some("high")),
        "prompt",
    )
    assert isinstance(built, Ok)
    argv, _ = built.ok
    assert argv[argv.index("--agent") + 1] == "evo-text"
    assert "--effort" not in argv


def test_leading_dash_model_is_rejected() -> None:
    result = build_lm_argv(
        LmEngineConfig(harness="claude", cwd=CWD, model=Some("--danger")), "prompt"
    )
    assert isinstance(result, Error)


@pytest.mark.parametrize("prompt", ["", "   ", "a\0b"])
def test_invalid_prompt_rejected(prompt: str) -> None:
    built = build_lm_argv(LmEngineConfig(harness="claude", cwd=CWD), prompt)
    assert isinstance(built, Error)
    assert isinstance(built.error, SchemaUsageError)


@pytest.mark.property
@given(
    st.sampled_from(sorted(LM_CLI_PROFILES)),
    st.from_regex(r"[a-z][a-z0-9.-]{0,20}", fullmatch=True),
    st.sampled_from(["low", "medium", "high"]),
)
def test_profiles_never_emit_billing_bypass_tokens(harness: str, model: str, effort: str) -> None:
    config = LmEngineConfig.model_validate(
        {"harness": harness, "cwd": CWD, "model": model, "effort": effort}
    )
    built = build_lm_argv(config, "prompt text")
    assert isinstance(built, Ok)
    argv, _ = built.ok
    assert not any(is_forbidden_subscription_arg(tok) for tok in argv if tok != "prompt text")


def test_complete_returns_scrubbed_text(kit: SimpleNamespace) -> None:
    sub = kit.ScriptedSubprocess(responder=lambda _: kit.claude_stream(f"answer {kit.SECRET}"))
    lm = _open(kit, sub)
    reply = lm.complete("question")
    assert isinstance(reply, Ok)
    assert kit.SECRET not in reply.ok
    assert reply.ok.startswith("answer")
    assert lm.launches_used == 1
    assert sub.requests[0].env == lm.env


def test_budget_exhaustion_trips_latch_and_blocks_further_launches(kit: SimpleNamespace) -> None:
    sub = kit.ScriptedSubprocess(responder=lambda _: kit.claude_stream("ok"))
    lm = _open(kit, sub, max_launches=1)
    assert isinstance(lm.complete("one"), Ok)
    second = lm.complete("two")
    assert isinstance(second, Error)
    assert second.error.reason_code == "launch_budget_exhausted"
    assert second.error.exit_code == NormativeExitCode.BILLING_GUARD
    assert lm.latch.is_tripped
    assert isinstance(lm.complete("three"), Error)
    assert len(sub.requests) == 1
    assert lm.launches_used == 1


def test_pre_tripped_latch_prevents_any_launch(kit: SimpleNamespace) -> None:
    latch = CampaignAbortLatch()
    latch.trip(
        SchemaUsageError(reason_code="abort", message=static_redacted_literal("campaign aborted"))
    )
    sub = kit.ScriptedSubprocess()
    lm = _open(kit, sub, latch=latch)
    result = lm.complete("question")
    assert isinstance(result, Error)
    assert result.error.reason_code == "abort"
    assert sub.requests == []
    assert lm.launches_used == 0


@pytest.mark.parametrize(
    ("code", "exit_code", "fatal"),
    [
        (3, NormativeExitCode.CREDENTIAL_UNAVAILABLE, True),
        (4, NormativeExitCode.BILLING_GUARD, True),
        (7, NormativeExitCode.QUOTA_CENSORED, True),
        (1, NormativeExitCode.VERIFIER_CASSETTE, False),
    ],
)
def test_cli_failures_are_classified_and_redacted(
    kit: SimpleNamespace, code: int, exit_code: NormativeExitCode, fatal: bool
) -> None:
    failed = SubprocessResult(
        returncode=code, stdout="", stderr=f"boom {kit.SECRET}", timed_out=False, duration_ms=1.0
    )
    lm = _open(kit, kit.ScriptedSubprocess(responder=lambda _: failed))
    result = lm.complete("question")
    assert isinstance(result, Error)
    assert result.error.exit_code == exit_code
    assert lm.latch.is_tripped is fatal
    assert kit.SECRET not in str(result.error.details)


def test_timeout_is_verifier_failure(kit: SimpleNamespace) -> None:
    timed = SubprocessResult(returncode=0, stdout="", stderr="", timed_out=True, duration_ms=9.0)
    result = _open(kit, kit.ScriptedSubprocess(responder=lambda _: timed)).complete("q")
    assert isinstance(result, Error)
    assert result.error.exit_code == NormativeExitCode.VERIFIER_CASSETTE


def test_tool_use_is_isolation_tamper(kit: SimpleNamespace) -> None:
    sub = kit.ScriptedSubprocess(
        responder=lambda _: kit.claude_tool_use() + kit.claude_stream("done")
    )
    lm = _open(kit, sub)
    result = lm.complete("question")
    assert isinstance(result, Error)
    assert result.error.reason_code == "reflection_tools_not_disabled"
    assert result.error.exit_code == NormativeExitCode.ISOLATION_TAMPER
    assert lm.latch.is_tripped


def test_empty_final_text_is_rejected(kit: SimpleNamespace) -> None:
    result = _open(kit, kit.ScriptedSubprocess(responder=lambda _: "")).complete("q")
    assert isinstance(result, Error)
    assert result.error.reason_code == "lm_empty_response"
