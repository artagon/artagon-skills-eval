"""Golden_v0 parity, per-CLI decoders, OTel reduction, and 4-layer fusion tests."""

from __future__ import annotations

import json
import random
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, cast

import pytest
from expression import Error, Ok, Some
from hypothesis import HealthCheck, given, settings, strategies as st

from artagon_eval_core.domain.errors import EvalResult, SchemaUsageError
from artagon_eval_core.domain.primitives import (
    HarnessName,
    parse_arm_id,
    parse_campaign_id,
    parse_task_id,
    parse_trial_id,
)
from artagon_eval_core.domain.trace_models import FourLayerTrialTrace, McpCallRecord
from artagon_eval_core.ports.effects import SubprocessResult
from artagon_eval_core.ports.fakes import FakeSecretScrubberPort
from artagon_eval_core.runtime.redact import SecretVault
from artagon_eval_core.shell import trial_fusion
from artagon_eval_core.shell.transcript import (
    DecodedTranscript,
    DecodedUsage,
    TrialIdentity,
    decode_agy_brain,
    decode_agy_stream,
    decode_claude,
    decode_codex_exec,
    decode_codex_rollout,
    decode_copilot,
    decode_transcript,
    fuse_trial_trace,
    merge_codex_transcripts,
    reduce_otel,
)
from artagon_eval_core.shell.transcript.common import (
    INT64_MAX,
    FaultLog,
    attempt,
    get_float,
    get_int,
    keep_valid,
    schema_failure,
    sum_usage,
)
from artagon_eval_core.shell.transcript.otel_metrics import reduce_metrics
from artagon_eval_core.shell.trial_fusion import (
    FusedLayers,
    FusionInput,
    TrialIdentity as HeadlessIdentity,
    fuse_headless_trial,
)
from artagon_eval_core.shell.workspace import TrialLayout

if TYPE_CHECKING:
    from collections.abc import Callable

    from artagon_eval_core.domain.planner_models import TrialPlan

GOLDEN_DIR = Path(__file__).resolve().parent / "fixtures" / "golden_v0"
METRIC_KEYS = (
    "cache_read_tokens",
    "cost_complete",
    "cost_usd",
    "file_diff_count",
    "hook_event_count",
    "input_tokens",
    "mcp_call_count",
    "mcp_cassette_miss_count",
    "otel_span_count",
    "output_tokens",
    "reasoning_tokens",
    "tool_call_count",
    "ttft_ms",
    "usage_complete",
)
type Json = dict[str, object]


def _ok[T](result: EvalResult[T]) -> T:
    match result:
        case Ok(value):
            return value
        case Error(err):
            pytest.fail(f"unexpected error: {err.reason_code}")


def _vault(*secrets: str) -> SecretVault:
    return SecretVault(secrets, enable_detect_secrets=False)


def _identity(trial_id: str = "trial-1", harness: str = "codex", **extra: object) -> TrialIdentity:
    fields: Json = {
        "trial_id": parse_trial_id(trial_id),
        "campaign_id": parse_campaign_id("camp-1"),
        "arm_id": parse_arm_id("arm-a"),
        "task_id": parse_task_id("task-1"),
        "harness": harness,
        "auth_mode": "subscription",
        "execution_mode": "headless",
        "status": "completed",
        "started_wall_ns": 900_000_000,
        "ended_wall_ns": 2_500_000_000,
    }
    fields.update(extra)
    return TrialIdentity.model_validate(fields)


def _jsonl(*rows: Json) -> str:
    return "".join(json.dumps(row) + "\n" for row in rows)


def _hook(trial: str, name: str, wall: int, mono: int, tool_id: str, payload: Json) -> Json:
    return {
        "trial_id": trial,
        "event_name": name,
        "recv_wall_ns": wall,
        "recv_mono_ns": mono,
        "transport": "unix_socket",
        "tool_name": cast("str", payload.get("tool_name", "Bash")),
        "tool_use_id": tool_id,
        "payload": payload,
    }


def _project(trace: FourLayerTrialTrace) -> Json:
    dumped = cast("Json", json.loads(trace.model_dump_json()))
    trial = cast("Json", dumped["trial"])
    projected: Json = {
        k: v for k, v in trial.items() if k not in METRIC_KEYS and k not in ("split", "effort")
    }
    projected["metrics"] = {key: trial[key] for key in METRIC_KEYS}
    spans = cast("list[Json]", dumped["spans"])
    projected["spans"] = [{k: v for k, v in s.items() if k != "redaction_applied"} for s in spans]
    for key in ("schema_version", "tool_calls", "mcp_calls", "file_diffs"):
        projected[key] = dumped[key]
    return projected


CLAUDE_COST_METRIC: Json = {
    "signal": "metrics",
    "resource_metrics": {
        "scopeMetrics": [
            {
                "metrics": [
                    {
                        "name": "claude_code.cost.usage",
                        "sum": {
                            "aggregationTemporality": 1,
                            "dataPoints": [
                                {"asDouble": 0.4, "startTimeUnixNano": "1", "timeUnixNano": "2"}
                            ],
                        },
                    }
                ]
            }
        ]
    },
}


def test_golden_v0_fused_traces_exact_parity() -> None:
    golden = cast("dict[str, Json]", json.loads((GOLDEN_DIR / "fused_traces_v0.json").read_text()))
    assert set(golden) == {"agy", "claude", "codex", "copilot"}
    for harness, expected in golden.items():
        identity = TrialIdentity.model_validate(
            {
                key: expected[key]
                for key in (
                    "trial_id",
                    "campaign_id",
                    "arm_id",
                    "task_id",
                    "harness",
                    "auth_mode",
                    "execution_mode",
                    "status",
                    "started_wall_ns",
                    "ended_wall_ns",
                    "model",
                    "exit_code",
                    "verified_success",
                )
            }
        )
        records = (CLAUDE_COST_METRIC,) if harness == "claude" else ()
        trace = _ok(fuse_trial_trace(identity, SecretVault(), otel_records=records))
        assert _project(trace) == expected, harness


def test_golden_v0_prepared_trials_fixture_imported_intact() -> None:
    prepared = cast(
        "dict[str, Json]", json.loads((GOLDEN_DIR / "prepared_trials_v0.json").read_text())
    )
    harnesses = {key.split(":", 1)[0] for key in prepared}
    assert harnesses == {"agy", "claude", "codex", "copilot"}
    assert all(entry["descriptor"] for entry in prepared.values())


def test_decode_claude_tool_use_result_usage_and_redaction() -> None:
    text = (
        _jsonl(
            {"type": "system", "subtype": "init", "model": "claude-sonnet-4-6"},
            {
                "type": "assistant",
                "message": {
                    "model": "claude-sonnet-4-6",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "tu-1",
                            "name": "Bash",
                            "input": {"cmd": "echo staged_secret_abc123"},
                        },
                        {"type": "text", "text": "Done with sk-ant-api03-abcdefghijklmnop"},
                    ],
                },
            },
            {
                "type": "user",
                "message": {
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "tu-1",
                            "is_error": True,
                            "content": "boom",
                        }
                    ]
                },
            },
            {
                "type": "result",
                "result": "final",
                "usage": {"input_tokens": 10, "output_tokens": 4, "cache_read_input_tokens": 2},
                "total_cost_usd": 0.01,
            },
        )
        + "not json\n"
    )
    decoded = _ok(decode_claude(text, _vault("staged_secret_abc123")))
    assert decoded.observed_model == Some("claude-sonnet-4-6")
    assert decoded.skipped_lines == 1
    assert [(c.tool_name, c.status) for c in decoded.tool_calls] == [("Bash", "error")]
    assert decoded.usage.input_tokens == Some(10)
    assert decoded.usage.cost_usd == Some(0.01)
    assert decoded.final_output_text == Some("final")
    assert "staged_secret_abc123" not in decoded.model_dump_json()


def test_decode_codex_exec_rollout_and_merge_prefers_canonical_call_ids() -> None:
    stream = _jsonl(
        {
            "type": "item.completed",
            "item": {
                "id": "item_9",
                "type": "command_execution",
                "command": "ls",
                "exit_code": 0,
                "status": "completed",
            },
        },
        {
            "type": "item.completed",
            "item": {"id": "item_10", "type": "agent_message", "text": "listed"},
        },
        {
            "type": "turn.completed",
            "usage": {
                "input_tokens": 50,
                "cached_input_tokens": 5,
                "output_tokens": 7,
                "reasoning_output_tokens": 3,
            },
        },
    )
    rollout = _jsonl(
        {"type": "turn_context", "payload": {"model": "gpt-5-codex"}},
        {
            "type": "response_item",
            "payload": {
                "type": "custom_tool_call",
                "call_id": "call_tx",
                "name": "exec",
                "input": "ls",
            },
        },
        {
            "type": "response_item",
            "payload": {"type": "function_call_output", "call_id": "call_tx", "output": "a b"},
        },
    )
    vault = _vault()
    exec_tx = _ok(decode_codex_exec(stream, vault))
    assert [(c.tool_name, c.status) for c in exec_tx.tool_calls] == [("shell", "ok")]
    assert exec_tx.usage.reasoning_tokens == Some(3)
    merged = _ok(merge_codex_transcripts(exec_tx, _ok(decode_codex_rollout(rollout, vault))))
    assert [c.tool_use_id for c in merged.tool_calls] == [Some("call_tx")]
    assert merged.usage.input_tokens == Some(50)
    assert merged.observed_model == Some("gpt-5-codex")
    assert merged.final_output_text == Some("listed")


def test_decode_agy_stream_and_brain() -> None:
    stream = _jsonl(
        {"event": "init", "init": {"session_id": "s1", "model": "gemini-4-carbon-high"}},
        {
            "event": "result",
            "result": {
                "status": "SUCCESS",
                "usage": {
                    "input_tokens": 310,
                    "output_tokens": 90,
                    "thinking_tokens": 120,
                    "cache_read_tokens": 50,
                },
            },
        },
    )
    brain = _jsonl(
        {
            "step_index": 1,
            "type": "PLANNER_RESPONSE",
            "status": "DONE",
            "tool_calls": [{"id": "tc-1", "name": "read_file", "args": {"Path": "src/x.py"}}],
        }
    )
    vault = _vault()
    decoded = _ok(decode_agy_stream(stream, vault))
    assert decoded.usage.reasoning_tokens == Some(120)
    assert decoded.observed_model == Some("gemini-4-carbon-high")
    steps = _ok(decode_agy_brain(brain, vault))
    assert [(c.tool_use_id, c.status) for c in steps.tool_calls] == [(Some("tc-1"), "ok")]


def test_decode_copilot_events_and_usage_file_override() -> None:
    events = _jsonl(
        {"type": "session.start", "data": {"model": "claude-sonnet-4.6"}},
        {
            "type": "tool.execution_start",
            "data": {
                "toolCallId": "call-9",
                "toolName": "write_file",
                "arguments": {"path": "ok.txt"},
            },
        },
        {
            "type": "tool.execution_complete",
            "data": {"toolCallId": "call-9", "success": False, "result": {"content": "denied"}},
        },
    )
    usage_file = json.dumps(
        {
            "models": {
                "claude-sonnet-4.6": {
                    "inputTokens": 420,
                    "outputTokens": 55,
                    "cacheReadTokens": 100,
                    "reasoningTokens": 12,
                }
            }
        }
    )
    decoded = _ok(decode_copilot(events, _vault(), usage_file_text=usage_file))
    assert [(c.tool_name, c.status) for c in decoded.tool_calls] == [("write_file", "error")]
    assert decoded.usage == DecodedUsage(
        input_tokens=Some(420),
        output_tokens=Some(55),
        cache_read_tokens=Some(100),
        reasoning_tokens=Some(12),
    )


HARNESSES: tuple[HarnessName, ...] = ("claude", "codex", "agy", "copilot")


@pytest.mark.parametrize("harness", HARNESSES)
def test_decode_transcript_dispatch_counts_malformed_lines(harness: HarnessName) -> None:
    decoded = _ok(decode_transcript(harness, "{bad\n[1,2]\n\n", _vault()))
    assert decoded.harness == harness
    assert decoded.skipped_lines == 2
    assert decoded.tool_calls == ()


def test_four_layer_agy_fusion_correlates_layers_and_redacts() -> None:
    vault = _vault("staged_custom_secret_xyz987")
    stream = _ok(
        decode_agy_stream(
            _jsonl(
                {"event": "init", "init": {"model": "gemini-4-carbon-high"}},
                {
                    "event": "result",
                    "result": {
                        "usage": {"input_tokens": 310, "output_tokens": 90, "thinking_tokens": 120}
                    },
                },
            ),
            vault,
        )
    )
    brain = _ok(
        decode_agy_brain(
            _jsonl(
                {
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "tool_calls": [
                        {
                            "id": "tc-1",
                            "name": "read_file",
                            "args": {"note": "Bearer super_secret_token_value_12345"},
                        }
                    ],
                }
            ),
            vault,
        )
    )
    hooks = (
        _hook(
            "trial-agy",
            "PreToolUse",
            1_000_000_000,
            500_000_000,
            "tc-1",
            {"tool_name": "read_file"},
        ),
        _hook(
            "trial-agy",
            "PostToolUse",
            1_035_000_000,
            535_000_000,
            "tc-1",
            {"tool_response": "sk-ant-api03-secret9999999999 staged_custom_secret_xyz987"},
        ),
    )
    otel: Json = {
        "signal": "traces",
        "trace_id": "abcd" * 8,
        "span_id": "1234" * 4,
        "parent_span_id": None,
        "name": "chat gemini-4-carbon-high",
        "span_kind": "chat",
        "start_wall_ns": 950_000_000,
        "end_wall_ns": 1_050_000_000,
        "ttft_ms": 42.5,
        "status": "ok",
        "attributes": {"gen_ai.response.model": "gemini-4-carbon-high"},
    }
    mcp = McpCallRecord.model_validate(
        {
            "trial_id": "trial-agy",
            "server_name": "context7",
            "seq": 0,
            "recv_wall_ns": 1,
            "recv_mono_ns": 1,
            "duration_ms": 5.0,
            "method": "tools/call",
            "match_tier": "normalized",
            "cassette_miss": False,
            "is_error": False,
        }
    )
    trace = _ok(
        fuse_trial_trace(
            _identity("trial-agy", "agy", model="gemini-4-carbon-high"),
            vault,
            hook_events=hooks,
            otel_records=(otel,),
            transcripts=(stream, brain),
            mcp_calls=(mcp,),
        )
    )
    trial = trace.trial
    assert trial.layers_present == ("hook", "otel", "transcript", "supervisor")
    assert trial.observed_model == Some("gemini-4-carbon-high")
    assert (trial.input_tokens, trial.reasoning_tokens, trial.ttft_ms) == (
        Some(310),
        Some(120),
        Some(42.5),
    )
    assert [(c.source_layer, c.duration_ms) for c in trace.tool_calls] == [("fused", Some(35.0))]
    assert trial.redacted_count >= 2
    raw = trace.model_dump_json()
    for leaked in (
        "super_secret_token_value_12345",
        "sk-ant-api03-secret9999999999",
        "staged_custom_secret_xyz987",
    ):
        assert leaked not in raw
    assert [e.event_index for e in trace.hook_events] == [0, 1]
    assert {s.span_id for s in trace.spans} >= {"root-trial-agy", "tool-0", "1234" * 4}


def _otlp_span(
    span_id: str,
    name: str,
    *,
    parent: str | None = None,
    start: int = 1_000_000_000,
    end: int = 1_050_000_000,
    attrs: dict[str, str] | None = None,
) -> Json:
    span: Json = {
        "traceId": "ab" * 16,
        "spanId": span_id,
        "name": name,
        "startTimeUnixNano": str(start),
        "endTimeUnixNano": str(end),
        "attributes": [{"key": k, "value": {"stringValue": v}} for k, v in (attrs or {}).items()],
        "status": {"code": "STATUS_CODE_UNSET"},
    }
    if parent is not None:
        span["parentSpanId"] = parent
    return span


def test_codex_code_mode_fusion_keeps_one_fused_row_and_drops_internal_spans() -> None:
    vault = _vault()
    noise = [
        _otlp_span(f"aa{i:014x}", name)
        for i, name in enumerate(("built_tools", "get_model_info", "model/list"))
    ]
    spans = [
        *noise,
        _otlp_span(
            "feeecbde7fcd01c9",
            "exec",
            end=2_212_890_000,
            attrs={"codex.tool.phase": "dispatch", "tool_name": "exec", "call_id": "call_4409"},
        ),
        _otlp_span("846d612d85473ac5", "dispatch_tool_call_with_state", parent="feeecbde7fcd01c9"),
        _otlp_span(
            "45b182b64be32914",
            "exec_command",
            parent="846d612d85473ac5",
            start=1_100_000_000,
            end=1_449_070_000,
            attrs={
                "codex.tool.phase": "dispatch",
                "tool_name": "exec_command",
                "call_id": "exec-5e3d",
            },
        ),
    ]
    payload: Json = {"resourceSpans": [{"scopeSpans": [{"spans": spans}]}]}
    stream = _ok(
        decode_codex_exec(
            _jsonl(
                {
                    "type": "item.completed",
                    "item": {
                        "id": "item_5",
                        "type": "command_execution",
                        "command": "head",
                        "exit_code": 0,
                        "status": "completed",
                    },
                }
            ),
            vault,
        )
    )
    rollout = _ok(
        decode_codex_rollout(
            _jsonl(
                {
                    "type": "response_item",
                    "payload": {
                        "type": "custom_tool_call",
                        "call_id": "call_4409",
                        "name": "exec",
                        "input": "x",
                    },
                }
            ),
            vault,
        )
    )
    hooks = (
        _hook(
            "trl-codex",
            "PreToolUse",
            1_110_000_000,
            100_000_000,
            "exec-5e3d",
            {"tool_name": "Bash", "tool_input": {"command": "head"}},
        ),
        _hook(
            "trl-codex",
            "PostToolUse",
            1_346_703_875,
            336_703_875,
            "exec-5e3d",
            {"tool_name": "Bash", "tool_response": "# Title"},
        ),
    )
    trace = _ok(
        fuse_trial_trace(
            _identity("trl-codex"),
            vault,
            hook_events=hooks,
            otel_records=(payload,),
            transcripts=(_ok(merge_codex_transcripts(stream, rollout)),),
        )
    )
    [call] = trace.tool_calls
    assert (call.source_layer, call.tool_name, call.tool_use_id) == (
        "fused",
        "Bash",
        Some("exec-5e3d"),
    )
    assert call.duration_ms.default_value(0.0) == pytest.approx(236.703875)
    otel_tools = {
        (s.tool_name, s.tool_use_id)
        for s in trace.spans
        if s.source_layer == "otel" and s.span_kind == "execute_tool"
    }
    assert [s.span_kind for s in trace.spans if s.source_layer == "otel"].count("chat") == 0
    assert otel_tools == {
        (Some("exec"), Some("call_4409")),
        (Some("exec_command"), Some("exec-5e3d")),
    }
    assert len([s for s in trace.spans if s.span_id.startswith("tool-")]) == 1
    child = next(s for s in trace.spans if s.span_id == "45b182b64be32914")
    assert child.parent_span_id == Some("root-trl-codex")  # unknown internal parent re-rooted


def _trace_span(
    span_id: str, parent: str | None, usage: tuple[int, int] | None, cost: float | None = None
) -> Json:
    attrs: Json = {}
    if usage is not None:
        attrs = {"gen_ai.usage.input_tokens": usage[0], "gen_ai.usage.output_tokens": usage[1]}
    if cost is not None:
        attrs["gen_ai.usage.cost_usd"] = cost
    return {
        "signal": "traces",
        "trace_id": "cc" * 16,
        "span_id": span_id,
        "parent_span_id": parent,
        "name": span_id,
        "span_kind": "invoke_agent",
        "start_wall_ns": 100,
        "end_wall_ns": 200,
        "status": "ok",
        "attributes": attrs,
    }


def test_otel_forest_rollup_dedupes_and_never_double_counts_deep_chains() -> None:
    multi = (
        _trace_span("p", None, (200, 50)),
        _trace_span("c1", "p", (100, 20)),
        _trace_span("c2", "p", (100, 30)),
    )
    summary = _ok(reduce_otel(multi, _vault()))
    assert (summary.usage.input_tokens, summary.usage.output_tokens, summary.usage_complete) == (
        Some(200),
        Some(50),
        True,
    )
    chain = [
        _trace_span(
            f"n{i}",
            f"n{i - 1}" if i else None,
            (60, 40) if i in (0, 1299) else None,
            0.002 if i in (0, 1299) else None,
        )
        for i in range(1300)
    ]
    chain.append(dict(chain[0]))
    deep = _ok(reduce_otel(tuple(chain), _vault()))
    assert (deep.usage.input_tokens, deep.usage.output_tokens) == (Some(60), Some(40))
    assert deep.usage.cost_usd == Some(0.002)
    assert len(deep.spans) == 1300


def _cum(
    res: str, scope: str, metric: str, start: str, end: str, in_v: int = 80, out_v: int = 40
) -> Json:
    points = [
        {
            "attributes": {"gen_ai.token.type": kind},
            "asInt": value,
            "startTimeUnixNano": start,
            "timeUnixNano": end,
        }
        for kind, value in (("input", in_v), ("output", out_v))
    ]
    return {
        "signal": "metrics",
        "resource_metrics": {
            "resource": {
                "attributes": [{"key": "service.instance.id", "value": {"stringValue": res}}]
            },
            "scopeMetrics": [
                {
                    "scope": {"name": scope},
                    "metrics": [
                        {"name": metric, "sum": {"aggregationTemporality": 2, "dataPoints": points}}
                    ],
                }
            ],
        },
    }


@pytest.mark.parametrize(
    ("label", "pair", "expected"),
    [
        (
            "resource",
            (
                _cum("r1", "s1", "gen_ai.client.token.usage", "10", "20"),
                _cum("r2", "s1", "gen_ai.client.token.usage", "10", "20"),
            ),
            240,
        ),
        (
            "scope",
            (
                _cum("r1", "s1", "gen_ai.client.token.usage", "10", "20"),
                _cum("r1", "s2", "gen_ai.client.token.usage", "10", "20"),
            ),
            240,
        ),
        (
            "metric",
            (
                _cum("r1", "s1", "gen_ai.client.token.usage", "10", "20"),
                _cum("r1", "s1", "subagent.token.usage", "10", "20"),
            ),
            240,
        ),
        (
            "start_epoch",
            (
                _cum("r1", "s1", "gen_ai.client.token.usage", "10", "20"),
                _cum("r1", "s1", "gen_ai.client.token.usage", "30", "40"),
            ),
            240,
        ),
        (
            "value_reset",
            (
                _cum("r1", "s1", "gen_ai.client.token.usage", "10", "20"),
                _cum("r1", "s1", "gen_ai.client.token.usage", "10", "40", 60, 30),
            ),
            210,
        ),
    ],
)
def test_cumulative_metric_streams_are_keyed_and_reset_aware(
    label: str, pair: tuple[Json, Json], expected: int
) -> None:
    usage = reduce_metrics(pair)
    assert usage.totals["input"] + usage.totals["output"] == expected, label
    assert usage.usage_complete, label


def test_metric_partial_completeness_cache_creation_cost_and_ttft() -> None:
    def delta(points: list[Json], name: str = "gen_ai.client.token.usage") -> Json:
        return {
            "signal": "metrics",
            "resource_metrics": {
                "scopeMetrics": [
                    {
                        "metrics": [
                            {
                                "name": name,
                                "sum": {"aggregationTemporality": 1, "dataPoints": points},
                            }
                        ]
                    }
                ]
            },
        }

    batch1 = delta(
        [
            {
                "attributes": {"gen_ai.token.type": t},
                "asInt": v,
                "startTimeUnixNano": "10",
                "timeUnixNano": "20",
            }
            for t, v in (("input", 100), ("output", 50))
        ]
    )
    batch2 = delta(
        [
            {
                "attributes": {"gen_ai.token.type": "input"},
                "asInt": 80,
                "startTimeUnixNano": "20",
                "timeUnixNano": "30",
            }
        ]
    )
    assert reduce_metrics((batch1, batch2)).usage_complete is False
    cc = delta(
        [
            {"attributes": {"type": t}, "asInt": v, "startTimeUnixNano": "10", "timeUnixNano": "20"}
            for t, v in (("input", 100), ("output", 50), ("cacheCreation", 300))
        ],
        "claude_code.token.usage",
    )
    cost = delta(
        [{"asDouble": 0.004, "startTimeUnixNano": "10", "timeUnixNano": "20"}],
        "claude_code.cost.usage",
    )
    ttft: Json = {
        "signal": "metrics",
        "resource_metrics": {
            "scopeMetrics": [
                {
                    "metrics": [
                        {
                            "name": "gen_ai.server.time_to_first_token",
                            "unit": "s",
                            "histogram": {"dataPoints": [{"min": 0.125, "sum": 0.5, "count": 2}]},
                        }
                    ]
                }
            ]
        },
    }
    summary = _ok(reduce_otel((cc, cost, ttft), _vault()))
    assert (summary.usage.input_tokens, summary.usage.output_tokens) == (Some(100), Some(50))
    assert summary.usage_complete
    assert summary.cost_complete
    assert summary.ttft_ms == Some(125.0)


def test_foreign_trial_hooks_dropped_and_foreign_rows_fail_closed() -> None:
    forged = _hook("other-trial", "PreToolUse", 100, 100, "forged-1", {"tool_name": "ForgedTool"})
    trace = _ok(fuse_trial_trace(_identity("t-red"), _vault(), hook_events=(forged,)))
    assert trace.hook_events == ()
    assert trace.tool_calls == ()
    foreign = McpCallRecord.model_validate(
        {
            "trial_id": "other-trial",
            "server_name": "s",
            "seq": 0,
            "recv_wall_ns": 1,
            "recv_mono_ns": 1,
            "duration_ms": 1.0,
            "method": "tools/list",
            "match_tier": "exact",
            "cassette_miss": False,
            "is_error": False,
        }
    )
    result = fuse_trial_trace(_identity("t-red"), _vault(), mcp_calls=(foreign,))
    assert isinstance(result.error if result.is_error() else None, SchemaUsageError)


def test_subagent_and_lifecycle_spans_derived_from_hooks() -> None:
    events = (
        {
            "trial_id": "t-sub",
            "event_name": "SessionStart",
            "recv_wall_ns": 1_000,
            "recv_mono_ns": 1,
        },
        {
            "trial_id": "t-sub",
            "event_name": "SubagentStart",
            "recv_wall_ns": 2_000,
            "recv_mono_ns": 2,
            "agent_id": "a1",
        },
        {
            "trial_id": "t-sub",
            "event_name": "SubagentStop",
            "recv_wall_ns": 5_000,
            "recv_mono_ns": 5,
            "agent_id": "a1",
        },
    )
    trace = _ok(fuse_trial_trace(_identity("t-sub"), _vault(), hook_events=events))
    kinds = {
        (s.span_kind, s.start_wall_ns, s.end_wall_ns)
        for s in trace.spans
        if s.source_layer == "hook"
    }
    assert kinds == {("hook_lifecycle", 1_000, 1_000), ("subagent", 2_000, 5_000)}
    assert [e.lifecycle_kind for e in trace.hook_events] == [
        Some("session_start"),
        Some("subagent_start"),
        Some("subagent_end"),
    ]


secret_text = st.from_regex(r"[A-Za-z0-9]{16,32}", fullmatch=True)


@pytest.mark.property
@given(staged=secret_text, ant=st.from_regex(r"[A-Za-z0-9_-]{14,24}", fullmatch=True))
def test_property_fused_trace_never_leaks_staged_or_pattern_secrets(staged: str, ant: str) -> None:
    token = f"sk-ant-{ant}"
    vault = _vault(staged)
    tx = _ok(
        decode_claude(
            _jsonl(
                {
                    "type": "assistant",
                    "message": {
                        "content": [
                            {
                                "type": "tool_use",
                                "id": "tu",
                                "name": "Bash",
                                "input": {"c": f"{staged} {token}"},
                            }
                        ]
                    },
                },
                {"type": "result", "result": f"done {staged}"},
            ),
            vault,
        )
    )
    hook = _hook(
        "trial-1",
        "PostToolUse",
        2_000_000_000,
        2,
        "tu",
        {"tool_name": "Bash", "tool_response": f"x {token} {staged}"},
    )
    otel = _trace_span("s1", None, None) | {"name": f"chat {staged}", "span_kind": "chat"}
    trace = _ok(
        fuse_trial_trace(
            _identity(), vault, hook_events=(hook,), otel_records=(otel,), transcripts=(tx,)
        )
    )
    raw = trace.model_dump_json()
    assert staged not in raw
    assert token not in raw
    assert trace.redaction_applied
    assert trace.trial.redaction_applied


@pytest.mark.property
@given(rnd=st.randoms(use_true_random=False), count=st.integers(min_value=1, max_value=8))
def test_property_hook_and_span_order_is_permutation_invariant(
    rnd: random.Random, count: int
) -> None:
    events = [
        _hook("trial-1", name, 1_000_000_000 + i * 10, i, f"id-{i // 2}", {"tool_name": "Bash"})
        for i, name in enumerate(["PreToolUse", "PostToolUse"] * count)
    ]
    shuffled = list(events)
    rnd.shuffle(shuffled)
    first = _ok(fuse_trial_trace(_identity(), FakeSecretScrubberPort(), hook_events=tuple(events)))
    second = _ok(
        fuse_trial_trace(_identity(), FakeSecretScrubberPort(), hook_events=tuple(shuffled))
    )
    assert first.model_dump_json() == second.model_dump_json()
    assert [c.call_index for c in first.tool_calls] == list(range(count))


@pytest.mark.property
@given(text=st.text(max_size=400), harness=st.sampled_from(HARNESSES))
def test_property_decoders_never_raise_on_arbitrary_text(text: str, harness: HarnessName) -> None:
    result = decode_transcript(harness, text, FakeSecretScrubberPort())
    assert isinstance(_ok(result), DecodedTranscript)


usage_opt = st.one_of(st.none(), st.integers(min_value=0, max_value=10**9))


@pytest.mark.property
@given(a=st.tuples(usage_opt, usage_opt), b=st.tuples(usage_opt, usage_opt))
def test_property_sum_usage_identity_and_commutativity(
    a: tuple[int | None, int | None], b: tuple[int | None, int | None]
) -> None:
    def mk(pair: tuple[int | None, int | None]) -> DecodedUsage:
        return DecodedUsage.model_validate({"input_tokens": pair[0], "output_tokens": pair[1]})

    ua, ub = mk(a), mk(b)
    assert sum_usage((ua, DecodedUsage())) == ua
    assert sum_usage((ua, ub)) == sum_usage((ub, ua))


@pytest.mark.property
@given(values=st.lists(st.integers(min_value=0, max_value=1000), min_size=1, max_size=12))
def test_property_monotone_cumulative_total_equals_last_value(values: list[int]) -> None:
    series = sorted(values)
    records = tuple(
        _cum("r", "s", "gen_ai.client.token.usage", "1", str(10 + i), v, v)
        for i, v in enumerate(series)
    )
    totals = reduce_metrics(records).totals
    assert totals["input"] == float(series[-1])


# --- R2-F05 / R2-F06: hostile telemetry degrades per record and never stops a trial ---

_FAULT_NAME = re.compile(r"[a-z_]+:[A-Za-z_]+")
_NOW_NS = 1_796_000_000_000_000_000  # a real wall clock: 19 decimal digits


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("12", 12),
        (12, 12),
        (str(_NOW_NS), _NOW_NS),
        (str(INT64_MAX), INT64_MAX),
        (str(INT64_MAX + 1), None),
        (INT64_MAX + 1, None),
        ("²", None),
        ("٣", None),
        (chr(0xFF11) + chr(0xFF12), None),  # fullwidth digits: `isdigit()` yet not ASCII
        ("9" * 20, None),
        ("9" * 5000, None),
        ("", None),
        ("-1", None),
        (-1, None),
        (True, None),
        (1.0, None),
        ([], None),
    ],
)
def test_get_int_accepts_only_ascii_digits_inside_int64(value: object, expected: object) -> None:
    assert get_int({"k": value}, "k") == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [(1, 1.0), (0.5, 0.5), (10**400, None), (float("inf"), None), (float("nan"), None), (-1, None)],
)
def test_get_float_treats_unrepresentable_numbers_as_absent(
    value: object, expected: object
) -> None:
    assert get_float({"k": value}, "k") == expected


@pytest.mark.parametrize("harness", HARNESSES)
@pytest.mark.parametrize("digits", ["²", "9" * 5000, "9" * 20])
def test_decoders_drop_a_hostile_token_count_and_keep_the_transcript(
    harness: HarnessName, digits: str
) -> None:
    usage = '{"input_tokens":"' + digits + '","output_tokens":7}'
    lines = (
        '{"type":"result","usage":' + usage + "}",
        '{"type":"turn.completed","usage":' + usage + "}",
        '{"type":"result","result":{"usage":' + usage + "}}",
        '{"type":"assistant.usage","data":' + usage + "}",
        '{"type":"result","usage":{"input_tokens":' + "9" * 5000 + "}}",
    )
    decoded = _ok(decode_transcript(harness, "\n".join(lines), FakeSecretScrubberPort()))
    assert decoded.usage.input_tokens.is_none()
    assert decoded.skipped_lines == 1  # the 5000-digit literal exceeds the interpreter limit
    assert decoded.event_count == 4


@pytest.mark.parametrize("status", [[], {}, {"code": []}, {"code": {}}, {"code": None}, [1], 1.5])
def test_unhashable_or_unknown_span_status_is_unset_not_a_crash(status: object) -> None:
    span = _otlp_span("ab" * 8, "exec", attrs={"gen_ai.tool.name": "exec"})
    span["status"] = status
    summary = _ok(
        reduce_otel(({"resourceSpans": [{"scopeSpans": [{"spans": [span]}]}]},), _vault())
    )
    assert [reduced.status for reduced in summary.spans] == ["unset"]


def test_real_nanosecond_timestamps_survive_the_digit_bound() -> None:
    span = _otlp_span("cd" * 8, "exec", start=_NOW_NS, end=_NOW_NS + 5, attrs={"tool_name": "x"})
    span["attributes"] = [{"key": "gen_ai.tool.name", "value": {"stringValue": "exec"}}]
    summary = _ok(
        reduce_otel(({"resourceSpans": [{"scopeSpans": [{"spans": [span]}]}]},), _vault())
    )
    assert [(s.start_wall_ns, s.end_wall_ns) for s in summary.spans] == [(_NOW_NS, _NOW_NS + 5)]


def _nested_array_value(depth: int) -> Json:
    node: Json = {"stringValue": "leaf"}
    for _ in range(depth):
        node = {"arrayValue": {"values": [node]}}
    return node


def test_one_span_that_raises_is_dropped_and_tallied_while_the_rest_reduce() -> None:
    good = _otlp_span("aa" * 8, "exec", attrs={"gen_ai.tool.name": "exec"})
    bad = _otlp_span("bb" * 8, "exec", attrs={"gen_ai.tool.name": "exec"})
    bad["attributes"] = [{"key": "deep", "value": _nested_array_value(5000)}]
    log = FaultLog()
    payload: Json = {"resourceSpans": [{"scopeSpans": [{"spans": [bad, good]}]}]}
    summary = _ok(reduce_otel((payload,), _vault(), log))
    assert [span.span_id for span in summary.spans] == ["aa" * 8]
    assert log.entries == ["otel_span:RecursionError"]


def test_metric_record_that_raises_is_dropped_whole_and_tallied() -> None:
    good = _cum("r", "s", "gen_ai.client.token.usage", "1", "10", 5, 5)
    resource = {"attributes": [{"key": "deep", "value": _nested_array_value(5000)}]}
    bad: Json = {"resourceMetrics": [{"resource": resource, "scopeMetrics": [{"metrics": []}]}]}
    log = FaultLog()
    usage = reduce_metrics((bad, good), log)
    assert usage.totals["input"] == 5.0
    assert log.entries == ["otel_metric:RecursionError"]


@pytest.mark.parametrize(
    "fault", [ValueError, TypeError, RecursionError, OverflowError, KeyError, IndexError]
)
def test_attempt_drops_every_listed_record_fault_and_tallies_its_static_name(
    fault: type[Exception],
) -> None:
    marker = "sk-ant-api03-must-not-reach-the-tally"

    def build(item: int) -> EvalResult[int]:
        if item == 1:
            raise fault(marker)
        return Ok(item) if item != 2 else schema_failure("invalid_record")

    log = FaultLog()
    assert keep_valid(build, range(4), "layer", log) == (0, 3)
    assert log.entries == [f"layer:{fault.__name__}", "layer:invalid_record"]
    assert marker not in "".join(log.entries)
    assert attempt(lambda: build(0), "layer").is_some()


def test_attempt_does_not_swallow_an_unlisted_exception() -> None:
    def build() -> EvalResult[int]:
        raise ZeroDivisionError

    with pytest.raises(ZeroDivisionError):
        _ = attempt(build, "layer")


def test_hostile_tool_call_and_model_degrade_inside_one_transcript() -> None:
    text = _jsonl(
        {"type": "system", "model": "bad model\n\x00"},
        {
            "type": "assistant",
            "message": {"content": [{"type": "tool_use", "id": "a", "name": "Bash", "input": {}}]},
        },
        {"type": "result", "result": "done", "usage": {"input_tokens": 3, "output_tokens": 4}},
    )
    decoded = _ok(decode_claude(text, FakeSecretScrubberPort()))
    assert [call.tool_name for call in decoded.tool_calls] == ["Bash"]
    assert (decoded.usage.input_tokens, decoded.usage.output_tokens) == (Some(3), Some(4))


_HOT_KEYS = [
    "type",
    "event",
    "event_name",
    "signal",
    "name",
    "model",
    "id",
    "call_id",
    "tool_use_id",
    "tool_name",
    "tool_id",
    "item",
    "payload",
    "data",
    "message",
    "content",
    "usage",
    "input",
    "output",
    "result",
    "status",
    "code",
    "attributes",
    "key",
    "value",
    "intValue",
    "doubleValue",
    "stringValue",
    "arrayValue",
    "values",
    "spanId",
    "traceId",
    "parentSpanId",
    "startTimeUnixNano",
    "endTimeUnixNano",
    "timeUnixNano",
    "resourceSpans",
    "scopeSpans",
    "spans",
    "span_id",
    "span_kind",
    "trace_id",
    "start_wall_ns",
    "end_wall_ns",
    "resourceMetrics",
    "scopeMetrics",
    "metrics",
    "sum",
    "gauge",
    "histogram",
    "dataPoints",
    "asInt",
    "asDouble",
    "min",
    "count",
    "unit",
    "resource",
    "scope",
    "aggregationTemporality",
    "ttft_ms",
    "trial_id",
    "recv_wall_ns",
    "recv_mono_ns",
    "pid",
    "ppid",
    "transport",
    "truncated",
    "is_error",
    "success",
    "error",
    "exit_code",
    "input_tokens",
    "output_tokens",
    "total_cost_usd",
    "gen_ai.usage.input_tokens",
    "gen_ai.request.model",
    "gen_ai.tool.name",
    "gen_ai.operation.name",
    "gen_ai.token.type",
    "role",
    "text",
]
_HOT_TEXT = [
    "assistant",
    "user",
    "result",
    "system",
    "tool_use",
    "tool_result",
    "text",
    "item.completed",
    "turn.completed",
    "response_item",
    "event_msg",
    "token_count",
    "function_call",
    "message",
    "traces",
    "execute_tool",
    "chat",
    "PreToolUse",
    "PostToolUse",
    "SubagentStart",
    "SubagentStop",
    "trial-1",
    "other-trial",
    "input",
    "output",
    "gen_ai.client.token.usage",
    "gen_ai.client.cost.usage",
    "gen_ai.server.time_to_first_token",
    "tool.execution_start",
    "tool.execution_complete",
    "assistant.usage",
    "STATUS_CODE_OK",
    "s",
]
_hostile_scalar = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(),
    st.sampled_from([0, 1, 2, -1, INT64_MAX, INT64_MAX + 1, 2**64, 10**400, _NOW_NS]),
    st.floats(allow_nan=True, allow_infinity=True),
    st.sampled_from([1e308, -1e308, 5e-324]),
    st.sampled_from(_HOT_TEXT),
    st.sampled_from(["", " ", "²", "٣", "9" * 19, "9" * 400, "bad model\n", "\ud800"]),
    st.text(max_size=6),
)
_hostile_json = st.recursive(
    _hostile_scalar,
    lambda children: st.one_of(
        st.lists(children, max_size=4),
        st.dictionaries(st.sampled_from(_HOT_KEYS), children, max_size=6),
    ),
    max_leaves=24,
)
_hostile_records = st.lists(
    st.one_of(
        _hostile_json, st.dictionaries(st.sampled_from(_HOT_KEYS), _hostile_json, max_size=8)
    ),
    max_size=6,
)


@pytest.mark.property
@given(records=_hostile_records, harness=st.sampled_from(HARNESSES))
def test_property_every_decoder_survives_recursive_hostile_events(
    records: list[object], harness: HarnessName
) -> None:
    text = "\n".join(json.dumps(record) for record in records)
    decoders = (
        lambda: decode_transcript(harness, text, FakeSecretScrubberPort()),
        lambda: decode_codex_rollout(text, FakeSecretScrubberPort()),
        lambda: decode_agy_brain(text, FakeSecretScrubberPort()),
    )
    for decode in decoders:
        decoded = _ok(decode())
        assert decoded.event_count + decoded.skipped_lines == len(records)
        assert json.loads(decoded.model_dump_json())["redaction_applied"] is True


@pytest.mark.property
@given(hooks=_hostile_records, otel=_hostile_records)
def test_property_fusion_survives_recursive_hostile_hook_and_otel_records(
    hooks: list[object], otel: list[object]
) -> None:
    """No fault class is filtered out: every record either fuses or is dropped and tallied."""
    log = FaultLog()
    trace = _ok(
        fuse_trial_trace(
            _identity(),
            FakeSecretScrubberPort(),
            hook_events=tuple(hooks),
            otel_records=tuple(otel),
            log=log,
        )
    )
    assert [event.event_index for event in trace.hook_events] == list(range(len(trace.hook_events)))
    assert all(_FAULT_NAME.fullmatch(entry) for entry in log.entries), log.entries
    dumped = json.loads(trace.model_dump_json())
    assert dumped["trial"]["trial_id"] == "trial-1"
    summary = _ok(reduce_otel(tuple(otel), FakeSecretScrubberPort()))
    assert all(0 <= span.start_wall_ns <= span.end_wall_ns <= INT64_MAX for span in summary.spans)


def _fusion_input(root: Path, stdout: str) -> FusionInput:
    for name in ("workspace", "home", "harness", "tmp", "bin", "trace", "quarantine"):
        (root / name).mkdir(exist_ok=True)
    layout = TrialLayout(
        trial_id=parse_trial_id("trial-1"),
        root=root,
        workspace=root / "workspace",
        home=root / "home",
        harness_home=root / "harness",
        tmp=root / "tmp",
        shim_bin=root / "bin",
        trace=root / "trace",
        quarantine=root / "quarantine",
    )
    result = SubprocessResult(
        returncode=0, stdout=stdout, stderr="", timed_out=False, duration_ms=1.0
    )
    return FusionInput(layout=layout, plan=cast("TrialPlan", None), result=result)


def _headless(
    observed: FusionInput, harness: HarnessName = "claude", scrubber: SecretVault | None = None
) -> EvalResult[FusedLayers]:
    identity = HeadlessIdentity(
        parse_campaign_id("camp-1"), parse_arm_id("arm-a"), parse_task_id("task-1"), harness
    )
    return fuse_headless_trial(
        observed,
        identity,
        "subscription",
        (1_000, 2_000),
        (),
        scrubber or FakeSecretScrubberPort(),
    )


def test_headless_fusion_keeps_good_telemetry_beside_records_that_used_to_abort(
    tmp_path: Path,
) -> None:
    """FABLE-03 probes: `²` tokens and list-valued span status raised out of the slot loop."""
    stdout = _jsonl(
        {"type": "result", "result": "done", "usage": {"input_tokens": "²"}},
        {"type": "result", "usage": {"input_tokens": 3, "output_tokens": 4}},
    )
    observed = _fusion_input(tmp_path, stdout)
    good = _otlp_span("aa" * 8, "exec", attrs={"gen_ai.tool.name": "exec"})
    hostile = [_otlp_span(f"{i:016x}", "exec", attrs={"gen_ai.tool.name": "exec"}) for i in (1, 2)]
    hostile[0]["status"] = []
    hostile[1]["status"] = {"code": []}
    payload = {"resourceSpans": [{"scopeSpans": [{"spans": [*hostile, good]}]}]}
    _ = (observed.layout.trace / "otel-spans.jsonl").write_text(
        json.dumps(payload) + "\n" + '{"resourceSpans":%s}\n' % ("9" * 5000), encoding="utf-8"
    )
    hook = _hook("trial-1", "PreToolUse", 1_500, 1, "id-1", {"tool_name": "Bash"})
    _ = (observed.layout.trace / "hook-events.jsonl").write_text(
        json.dumps(hook) + '\n{"trial_id":"trial-1","recv_wall_ns":%s}\n' % ("9" * 5000),
        encoding="utf-8",
    )
    fused = _ok(_headless(observed))
    assert {span.span_id for span in fused.spans} >= {"aa" * 8, f"{1:016x}", f"{2:016x}"}
    assert [event.event_name for event in fused.hook_events] == ["PreToolUse"]
    assert fused.diagnostics == ()
    assert not any(span.span_id.startswith("degraded-") for span in fused.spans)


def test_headless_fusion_withholds_a_layer_that_still_fails_and_flags_the_trial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    observed = _fusion_input(tmp_path, _jsonl({"type": "result", "result": "done"}))
    span = _otlp_span("aa" * 8, "exec", attrs={"gen_ai.tool.name": "exec"})
    payload = {"resourceSpans": [{"scopeSpans": [{"spans": [span]}]}]}
    _ = (observed.layout.trace / "otel-spans.jsonl").write_text(json.dumps(payload), "utf-8")
    marker = "sk-ant-api03-raised-inside-fusion"
    real_fuse = cast("Callable[..., object]", fuse_trial_trace)

    def fragile(*args: object, otel_records: tuple[object, ...], **kwargs: object) -> object:
        if otel_records:
            raise KeyError(marker)
        return real_fuse(*args, otel_records=otel_records, **kwargs)

    monkeypatch.setattr(trial_fusion, "fuse_trial_trace", fragile)
    fused = _ok(_headless(observed, scrubber=_vault(marker)))
    assert fused.diagnostics == ("fusion:KeyError x1", "fusion:otel_layer_dropped x1")
    flags = [span for span in fused.spans if span.span_id == "degraded-trial-1"]
    assert [(flag.span_kind, flag.source_layer, flag.status) for flag in flags] == [
        ("supervisor", "supervisor", "error")
    ]
    assert "otel_layer_dropped" in flags[0].name
    assert marker not in repr(fused)
    assert "transcript" in fused.layers_present


def test_headless_fusion_fails_closed_only_when_supervisor_facts_are_invalid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    observed = _fusion_input(tmp_path, "")

    def broken(*_args: object, **_kwargs: object) -> object:
        raise IndexError

    monkeypatch.setattr(trial_fusion, "fuse_trial_trace", broken)
    result = _headless(observed)
    assert result.is_error()
    assert isinstance(result.error, SchemaUsageError)
    assert result.error.reason_code == "trial_fusion_failed"


@pytest.mark.property
@settings(suppress_health_check=[HealthCheck.too_slow])
@given(
    hooks=_hostile_records,
    otel=_hostile_records,
    stdout=_hostile_records,
    harness=st.sampled_from(HARNESSES),
)
def test_property_headless_fusion_never_raises_and_never_errors_on_hostile_telemetry(
    hooks: list[object], otel: list[object], stdout: list[object], harness: HarnessName
) -> None:
    with TemporaryDirectory() as directory:
        text = "\n".join(json.dumps(record) for record in stdout)
        observed = _fusion_input(Path(directory), text)
        for name, records in (("hook-events.jsonl", hooks), ("otel-spans.jsonl", otel)):
            lines = "\n".join(json.dumps(record) for record in records)
            _ = (observed.layout.trace / name).write_text(lines, encoding="utf-8")
        fused = _ok(_headless(observed, harness))
    assert "supervisor" in fused.layers_present
    assert all(_FAULT_NAME.fullmatch(entry.split(" x")[0]) for entry in fused.diagnostics)
    assert bool(fused.diagnostics) == any(s.span_id == "degraded-trial-1" for s in fused.spans)
