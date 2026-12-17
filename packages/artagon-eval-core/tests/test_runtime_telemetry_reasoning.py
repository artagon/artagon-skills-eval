"""Unit, DuckDB integration, and Hypothesis tests for Gap 3 (telemetry) and Gap 4 (reasoning)."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import shlex
import stat
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import SupportsIndex, cast, overload

import jsonschema
import pytest
from expression import NOTHING, Error, Ok, Some
from hypothesis import example, given, strategies as st
from rpds import HashTrieMap

from artagon_eval_core.cli.overlays import OverlayTarget
from artagon_eval_core.cli.services import RunRequest
from artagon_eval_core.cli.wiring import build_live_services
from artagon_eval_core.domain.auth import CampaignBudget, SubscriptionAuth
from artagon_eval_core.domain.planner_models import PinnedBinaryIdentity, TrialPlan
from artagon_eval_core.domain.primitives import (
    parse_arm_id,
    parse_campaign_id,
    parse_task_id,
)
from artagon_eval_core.domain.protocol import ArmSpec, DraftProtocol
from artagon_eval_core.domain.splits import ProtocolTaskSpec
from artagon_eval_core.ports.effects import (
    KeyringProjectionLease,
    KeyringProjectionSpec,
    SubprocessResult,
)
from artagon_eval_core.ports.fakes import FakeKeyringPort
from artagon_eval_core.runtime.latch import CampaignAbortLatch
from artagon_eval_core.runtime.redact import SecretVault
from artagon_eval_core.shell.cassette_io import thaw_json
from artagon_eval_core.shell.catalog_loader import load_schema
from artagon_eval_core.shell.custody_fs import PosixFilesystemPort, tamper
from artagon_eval_core.shell.materializer import MaterializerDeps
from artagon_eval_core.shell.materializer_auth import AuthProbe
from artagon_eval_core.shell.transcript import (
    DecodedReasoning,
    DecodedToolCall,
    DecodedUsage,
    decode_claude,
    decode_codex_exec,
    decode_codex_rollout,
    merge_codex_transcripts,
)
from artagon_eval_core.shell.transcript.builder import MAX_REASONING_TEXT_CHARS
from artagon_eval_core.shell.transcript.codex_merge import (
    merge_codex_reasoning,
    reconcile_codex_tool_calls,
)
from artagon_eval_core.shell.trial_executor import (
    TrialDeps,
    TrialIdentity,
    TrialSession,
    TrialSpec,
    execute_trial,
    open_trial,
)
from artagon_eval_core.shell.trial_fusion import FusionInput, fuse_headless_trial
from artagon_eval_core.shell.trial_subprocess import PosixSubprocessPort, SystemClockPort
from artagon_eval_core.shell.workspace import create_trial_layout, resolve_eval_base_dir
from artagon_eval_core.store.duckdb_query import DuckDbTraceStore

_FAULT_NAME = re.compile(r"[a-z_]+:[A-Za-z_]+")


def _real(path: Path) -> Path:
    return Path(os.path.realpath(path))


def _sub_res(stdout: str = "", *, returncode: int = 0) -> SubprocessResult:
    return SubprocessResult(
        returncode=returncode, stdout=stdout, stderr="", timed_out=False, duration_ms=1.0
    )


def _jsonl(*items: dict[str, object]) -> str:
    return "\n".join(json.dumps(item) for item in items) + "\n"


def _write_exec(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text(body, encoding="utf-8")
    path.chmod(0o700)
    return path


def _ok[T](res: Ok[T] | Error[object]) -> T:
    assert isinstance(res, Ok), res
    return res.ok


# ----------------------------------------- End-to-end LiveCampaignService + DuckDB


def _make_codex_cli(root: Path, canary: str, encrypted_blob: str) -> tuple[Path, Path]:
    real_bin = _write_exec(
        root / "cellar" / "codex-real",
        f"#!{sys.executable}\n"
        "import json, os, pathlib, sys\n"
        "prompt = sys.argv[-1]\n"
        "codex_home = pathlib.Path(os.environ['CODEX_HOME'])\n"
        "sessions = codex_home / 'sessions' / '2026' / '12' / '15'\n"
        "sessions.mkdir(parents=True, exist_ok=True)\n"
        "rollout = sessions / 'rollout-2026-12-15.jsonl'\n"
        "rollout.write_text('\\n'.join([\n"
        "    json.dumps({'type': 'session_meta', 'payload': {'id': 'thr-main'}}),\n"
        "    json.dumps({'type': 'turn_context', 'payload': {'model': 'gpt-5.4-codex'}}),\n"
        "    json.dumps({'type': 'response_item', 'payload': {\n"
        "        'type': 'reasoning', 'id': 'rs_1',\n"
        f"        'summary': [{{'type': 'summary_text', 'text': 'Check key {canary}'}}],\n"
        f"        'encrypted_content': '{encrypted_blob}',\n"
        "    }}),\n"
        "    json.dumps({'type': 'response_item', 'payload': {\n"
        "        'type': 'message', 'id': 'msg_c1', 'role': 'assistant', 'phase': 'commentary',\n"
        "        'content': [{'type': 'output_text', 'text': 'Inspecting workspace'}],\n"
        "    }}),\n"
        "    json.dumps({'type': 'event_msg', 'payload': {\n"
        "        'type': 'token_count', 'info': {'total_token_usage': {\n"
        "            'input_tokens': 120, 'cached_input_tokens': 40,\n"
        "            'output_tokens': 55, 'reasoning_output_tokens': 19,\n"
        "        }},\n"
        "    }}),\n"
        "]) + '\\n', encoding='utf-8')\n"
        "print(json.dumps({'type': 'thread.started', 'thread_id': 'thr-main'}))\n"
        "print(json.dumps({'type': 'item.completed', 'item': {\n"
        "    'id': 'item_final', 'type': 'agent_message', 'text': f'Answer:{prompt}',\n"
        "}}))\n"
        "print(json.dumps({'type': 'turn.completed', 'usage': {\n"
        "    'input_tokens': 120, 'cached_input_tokens': 40, 'output_tokens': 55,\n"
        "}}))\n",
    )
    bin_dir = root / "homebrew-bin"
    bin_dir.mkdir()
    os.symlink(real_bin, bin_dir / "codex")
    return real_bin, bin_dir


def _codex_operator_env(root: Path, bin_dir: Path) -> dict[str, str]:
    op_home = root / "operator-home"
    codex_dir = op_home / ".codex"
    codex_dir.mkdir(parents=True)
    _ = (codex_dir / "auth.json").write_text('{"tokens": {"access_token": "tok"}}\n', "utf-8")
    return {"HOME": str(op_home), "PATH": f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}"}


def _assert_trial_row(row: tuple[object, ...], expected_split: str, expected_ans: str) -> None:
    assert (row[0], row[1], row[2], row[3], row[5], row[11]) == (
        "completed",
        "gpt-5.4",
        "gpt-5.4-codex",
        "high",
        expected_split,
        expected_ans,
    )
    assert isinstance(row[4], str)
    assert row[4].startswith("blk-")
    assert (row[6], row[7], row[8], row[9], row[10]) == (120, 55, 40, 19, True)


def _assert_reasoning_spans_joined_to_root(
    store: DuckDbTraceStore,
    camp_dir: Path,
    canary: str,
    encrypted_blob: str,
    *,
    allow_holdout: bool,
    expected_splits: tuple[str, ...],
) -> None:
    # QA-7: Query spans directly (without JOIN trials) so orphan holdout spans cannot hide.
    direct = _ok(
        store.query_readonly_sql(
            camp_dir,
            "SELECT trial_id, span_id FROM spans "
            "WHERE span_kind = 'chat' AND source_layer = 'transcript' ORDER BY trial_id, span_id",
            allow_holdout=allow_holdout,
        )
    )
    assert len(direct.rows) == 2 * len(expected_splits)
    joined = _ok(
        store.query_readonly_sql(
            camp_dir,
            "SELECT r.trial_id, t.split, r.span_id, r.name, r.parent_span_id, root.span_id, "
            "root.parent_span_id, r.attributes_json FROM spans r "
            "JOIN trials t ON r.trial_id = t.trial_id "
            "LEFT JOIN spans root ON r.trial_id = root.trial_id "
            "AND r.parent_span_id = root.span_id "
            "WHERE r.span_kind = 'chat' AND r.source_layer = 'transcript' "
            "ORDER BY t.split, r.span_id",
            allow_holdout=allow_holdout,
        )
    )
    expected_rows = [
        (sp, sid, name)
        for sp in expected_splits
        for sid, name in (
            ("reasoning-0", "reasoning:summary"),
            ("reasoning-1", "reasoning:commentary"),
        )
    ]
    assert [(row[1], row[2], row[3]) for row in joined.rows] == expected_rows
    assert [(row[4], row[5], row[6]) for row in joined.rows] == [
        (f"root-{row[0]}", f"root-{row[0]}", None) for row in joined.rows
    ]
    attrs = json.loads(str(joined.rows[0][7]))
    assert (attrs["reasoning.encrypted_present"], attrs["reasoning.item_id"]) == (True, "rs_1")
    all_json = " ".join(str(r[7]) for r in joined.rows)
    assert (canary in all_json, encrypted_blob in all_json) == (False, False)


def test_live_campaign_default_cleanup_preserves_rollout_and_quarantines_holdout(
    tmp_path: Path,
) -> None:
    """Default keep_workspaces=False removes workspaces while DuckDB keeps train & isolates test."""
    root = _real(tmp_path)
    vault = SecretVault()
    canary, blob = "synthetic-codex-marker-98765", "gAAAAAB_RAW_ENCRYPTED_NEVER_LEAK_999"
    _, bin_dir = _make_codex_cli(root, canary, blob)
    vault.register_exact_secrets((canary,))
    services = build_live_services(
        scrubber=vault,
        env=_codex_operator_env(root, bin_dir),
        system_name="Darwin",
        runner=PosixSubprocessPort(),
        clock=SystemClockPort(),
    )
    assert services.campaign is not None

    draft = DraftProtocol.model_validate(
        {
            "campaign_id": "camp-cleanup-split",
            "seed": 7,
            "budget": CampaignBudget(max_wall_seconds=30),
            "tasks": (
                ProtocolTaskSpec(
                    task_id=parse_task_id("task-train"), prompt="train-p", split=Some("train")
                ),
                ProtocolTaskSpec(
                    task_id=parse_task_id("task-test"), prompt="test-p", split=Some("test")
                ),
            ),
            "arms": (
                ArmSpec.model_validate(
                    {
                        "arm_id": "arm-a",
                        "harness": "codex",
                        "auth": SubscriptionAuth(),
                        "model": "gpt-5.4",
                        "effort": "high",
                    }
                ),
            ),
        }
    )
    frozen = _ok(_ok(draft.resolve(allow_host_pin=True)).freeze("a" * 64, "2026-12-15T00:00:00Z"))
    camp_dir, work_dir = root / "camp-out", root / "work"
    status = _ok(
        services.campaign.run(
            RunRequest(
                manifest=frozen,
                campaign_dir=camp_dir,
                target=OverlayTarget(repo_root=root, work_dir=work_dir),
            )
        )
    )
    assert status.recorded_traces == 2
    assert [p for p in work_dir.iterdir() if p.is_dir()] == []

    store = DuckDbTraceStore(scrubber=vault)
    sql = (
        "SELECT status, model, observed_model, effort, block_id, split, "
        "input_tokens, output_tokens, cache_read_tokens, reasoning_tokens, "
        "usage_complete, final_output_text FROM trials ORDER BY split"
    )
    # Public DB has ONLY the train trial and its root-linked reasoning spans.
    pub_rows = _ok(store.query_readonly_sql(camp_dir, sql, allow_holdout=False)).rows
    assert len(pub_rows) == 1
    _assert_trial_row(pub_rows[0], "train", "Answer:train-p")
    _assert_reasoning_spans_joined_to_root(
        store, camp_dir, canary, blob, allow_holdout=False, expected_splits=("train",)
    )

    # Full DB (allow_holdout=True) retains both test and train rows AND their reasoning spans.
    full_rows = _ok(store.query_readonly_sql(camp_dir, sql, allow_holdout=True)).rows
    assert len(full_rows) == 2
    _assert_trial_row(full_rows[0], "test", "Answer:test-p")
    _assert_trial_row(full_rows[1], "train", "Answer:train-p")
    _assert_reasoning_spans_joined_to_root(
        store, camp_dir, canary, blob, allow_holdout=True, expected_splits=("test", "train")
    )
    # QA-7: Confirm zero rows for the holdout test trial_id exist directly in public spans.
    [(holdout_tid,)] = _ok(
        store.query_readonly_sql(
            camp_dir, "SELECT trial_id FROM trials WHERE split = 'test'", allow_holdout=True
        )
    ).rows
    pub_direct = _ok(
        store.query_readonly_sql(
            camp_dir, "SELECT trial_id, span_id FROM spans", allow_holdout=False
        )
    ).rows
    assert all(row[0] != holdout_tid for row in pub_direct)


def test_live_campaign_keep_workspaces_validates_descriptor_schema_and_receipt(
    tmp_path: Path,
) -> None:
    root = _real(tmp_path)
    vault = SecretVault()
    real_bin, bin_dir = _make_codex_cli(root, "canary-schema-1234", "gAAAAAB_BLOB")
    services = build_live_services(
        scrubber=vault,
        env=_codex_operator_env(root, bin_dir),
        system_name="Darwin",
        runner=PosixSubprocessPort(),
        clock=SystemClockPort(),
    )
    assert services.campaign is not None
    draft = DraftProtocol.model_validate(
        {
            "campaign_id": "camp-schema-1",
            "seed": 3,
            "budget": CampaignBudget(max_wall_seconds=30),
            "tasks": (
                ProtocolTaskSpec(task_id=parse_task_id("t1"), prompt="hi", split=Some("train")),
            ),
            "arms": (
                ArmSpec.model_validate(
                    {
                        "arm_id": "arm-a",
                        "harness": "codex",
                        "auth": SubscriptionAuth(),
                        "model": "gpt-5.4",
                    }
                ),
            ),
        }
    )
    frozen = _ok(_ok(draft.resolve(allow_host_pin=True)).freeze("b" * 64, "2026-12-15T00:00:00Z"))
    camp_dir, work_dir = root / "camp-schema", root / "work-schema"
    _ = _ok(
        services.campaign.run(
            RunRequest(
                manifest=frozen,
                campaign_dir=camp_dir,
                target=OverlayTarget(repo_root=root, work_dir=work_dir),
                keep_workspaces=True,
            )
        )
    )
    [trial_root] = [p for p in work_dir.iterdir() if p.is_dir()]
    desc_path = trial_root / "descriptor.json"
    wrapper_path = trial_root / "shim-bin" / "codex"
    receipt_path = trial_root / "trace" / "shim-exec.json"
    assert (
        stat.S_IMODE(os.lstat(desc_path).st_mode),
        stat.S_IMODE(os.lstat(wrapper_path).st_mode),
        stat.S_IMODE(os.lstat(receipt_path).st_mode),
    ) == (0o600, 0o700, 0o600)
    schema = _ok(load_schema("descriptor"))
    desc_doc = json.loads(desc_path.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator(cast("dict[str, object]", thaw_json(schema))).validate(desc_doc)
    assert (desc_doc["real_binary"], desc_doc["extra_argv"]) == (str(real_bin), [])
    assert shlex.quote(sys.executable) in wrapper_path.read_text(encoding="utf-8")
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert (
        receipt["schema_version"],
        receipt["billing_guard_verified"],
        receipt["observed_binary_sha256"],
    ) == ("harness-eval-shim-exec/v1", True, hashlib.sha256(real_bin.read_bytes()).hexdigest())


# --------------------------- QA-1: thinking-only structured stream & DuckDB


def test_thinking_only_structured_stream_never_leaks_opaque_blobs_into_final_output(
    tmp_path: Path,
) -> None:
    """Thinking-only Claude stream keeps final_output_text=NOTHING with zero blob leakage."""
    root = _real(tmp_path)
    opaque_sig = "EqoB_OPAQUE_CLAUDE_SIG_NEVER_LEAK"
    opaque_data = "EoYC_OPAQUE_REDACTED_DATA_NEVER_LEAK"
    emit_code = (
        "import json; "
        f"print(json.dumps({{'type': 'assistant', 'message': {{'model': 'claude-sonnet-4-6', "
        f"'content': [{{'type': 'thinking', 'thinking': 'Deep thought', 'signature': {opaque_sig!r}}}, "
        f"{{'type': 'redacted_thinking', 'data': {opaque_data!r}}}]}}}}))"
    )
    fs = PosixFilesystemPort()
    vault = SecretVault()
    keyring = FakeKeyringPort()
    keyring.leases[
        KeyringProjectionSpec(auth_mode="subscription", harness="claude", require_dbus_proxy=False)
    ] = KeyringProjectionLease(projected_env=HashTrieMap())
    probe = AuthProbe(
        env={"CLAUDE_CODE_OAUTH_TOKEN": "synthetic-oauth-tok-123"},
        system_name="Darwin",
        operator_home=root,
        read_eval_token=lambda _n: Ok("synthetic-claude-eval-tok"),
    )
    deps = TrialDeps(
        fs=fs,
        runner=PosixSubprocessPort(),
        clock=SystemClockPort(),
        scrubber=vault,
        keyring=keyring,
        materializer=MaterializerDeps(fs, probe, lambda _r: Error(tamper("no_key"))),
        latch=CampaignAbortLatch(),
    )
    base = _ok(resolve_eval_base_dir(fs, preferred=root / "base", verify_ancestors=False))
    session = _ok(open_trial(deps, base, "trial-think-only", enable_otlp=False))

    def build_spec(active: TrialSession) -> Ok[TrialSpec]:
        layout = active.layout
        plan = TrialPlan(
            trial_id=layout.trial_id,
            harness="claude",
            binary=PinnedBinaryIdentity(
                real_binary=sys.executable,
                sha256="c" * 64,
                size=1,
                mtime_ns=1,
                effective_pin_mode="host",
            ),
            argv=(sys.executable, "-c", emit_code),
            cwd=str(layout.workspace),
            env=HashTrieMap({"HOME": str(layout.home), "PATH": "/usr/bin:/bin"}),
            secret_env_keys=("CLAUDE_CODE_OAUTH_TOKEN",),
            scrubbed_env_keys=(),
        )
        return Ok(
            TrialSpec(
                identity=TrialIdentity(
                    parse_campaign_id("camp-think"),
                    parse_arm_id("arm-a"),
                    parse_task_id("task-1"),
                    "claude",
                    split=Some("train"),
                ),
                plan=plan,
                auth=SubscriptionAuth(),
                timeout_seconds=20.0,
            )
        )

    outcome = _ok(execute_trial(deps, session, build_spec))
    assert outcome.trace.final_output_text == NOTHING
    dumped = outcome.trace.model_dump_json()
    assert opaque_sig not in dumped
    assert opaque_data not in dumped
    chat = [s for s in outcome.trace.spans if s.span_kind == "chat"]
    assert [(s.span_id, s.parent_span_id, s.name) for s in chat] == [
        ("reasoning-0", Some("root-trial-think-only"), "reasoning:thinking"),
        ("reasoning-1", Some("root-trial-think-only"), "reasoning:encrypted"),
    ]
    store = DuckDbTraceStore(scrubber=vault)
    camp_dir = root / "camp-think-db"
    _ = _ok(store.compact_campaign(camp_dir, (outcome.trace,)))
    rows = _ok(store.query_readonly_sql(camp_dir, "SELECT final_output_text FROM trials")).rows
    assert rows == ((None,),)


@pytest.mark.parametrize(
    "prefix",
    [
        pytest.param("", id="unprefixed-truncated"),
        pytest.param("Warning: CLI update available\n", id="prefixed-truncated"),
    ],
)
def test_truncated_structured_stdout_never_leaks_opaque_fields_into_final_output(
    tmp_path: Path, prefix: str
) -> None:
    """QA-1: Truncated JSON line (unprefixed or prefixed) suppresses raw stdout fallback."""
    root = _real(tmp_path)
    opaque_sig = "EqoB_TRUNCATED_CLAUDE_SIG_NEVER_LEAK"
    truncated_json = (
        prefix
        + '{"type":"assistant","message":{"content":[{"type":"thinking",'
        + f'"thinking":"Deep","signature":"{opaque_sig}'
    )
    emit_code = f"import sys; sys.stdout.write({truncated_json!r})"
    fs, vault = PosixFilesystemPort(), SecretVault()
    keyring = FakeKeyringPort()
    keyring.leases[
        KeyringProjectionSpec(auth_mode="subscription", harness="claude", require_dbus_proxy=False)
    ] = KeyringProjectionLease(projected_env=HashTrieMap())
    probe = AuthProbe(
        env={"CLAUDE_CODE_OAUTH_TOKEN": "synthetic-oauth-tok-trunc"},
        system_name="Darwin",
        operator_home=root,
        read_eval_token=lambda _n: Ok("synthetic-claude-eval-tok"),
    )
    deps = TrialDeps(
        fs=fs,
        runner=PosixSubprocessPort(),
        clock=SystemClockPort(),
        scrubber=vault,
        keyring=keyring,
        materializer=MaterializerDeps(fs, probe, lambda _r: Error(tamper("no_key"))),
        latch=CampaignAbortLatch(),
    )
    base = _ok(resolve_eval_base_dir(fs, preferred=root / "base", verify_ancestors=False))
    session = _ok(open_trial(deps, base, "trial-trunc-1", enable_otlp=False))

    def build_spec(active: TrialSession) -> Ok[TrialSpec]:
        layout = active.layout
        plan = TrialPlan(
            trial_id=layout.trial_id,
            harness="claude",
            binary=PinnedBinaryIdentity(
                real_binary=sys.executable,
                sha256="d" * 64,
                size=1,
                mtime_ns=1,
                effective_pin_mode="host",
            ),
            argv=(sys.executable, "-c", emit_code),
            cwd=str(layout.workspace),
            env=HashTrieMap({"HOME": str(layout.home), "PATH": "/usr/bin:/bin"}),
            secret_env_keys=("CLAUDE_CODE_OAUTH_TOKEN",),
            scrubbed_env_keys=(),
        )
        return Ok(
            TrialSpec(
                identity=TrialIdentity(
                    parse_campaign_id("camp-trunc"),
                    parse_arm_id("arm-a"),
                    parse_task_id("task-1"),
                    "claude",
                    split=Some("train"),
                ),
                plan=plan,
                auth=SubscriptionAuth(),
                timeout_seconds=20.0,
            )
        )

    outcome = _ok(execute_trial(deps, session, build_spec))
    assert outcome.trace.final_output_text == NOTHING
    assert opaque_sig not in outcome.trace.model_dump_json()
    store = DuckDbTraceStore(scrubber=vault)
    camp_dir = root / "camp-trunc-db"
    _ = _ok(store.compact_campaign(camp_dir, (outcome.trace,)))
    rows = _ok(store.query_readonly_sql(camp_dir, "SELECT final_output_text FROM trials")).rows
    assert rows == ((None,),)


# ---------------------- SOL-3/QA-3/SOL-4/SOL-5/SOL-6/SOL-7/F2/QA-6 regressions


@pytest.mark.parametrize(
    ("primary_name", "secondary_name"),
    [
        pytest.param("rollout-a.jsonl", "rollout-b.jsonl", id="primary-first"),
        pytest.param("rollout-z.jsonl", "rollout-a.jsonl", id="secondary-first"),
    ],
)
def test_codex_multi_rollout_excludes_foreign_session_and_is_order_independent(
    tmp_path: Path, primary_name: str, secondary_name: str
) -> None:
    """SOL-3/QA-3: Primary session wins cleanly with exact 100 tokens; foreign child excluded."""
    root = _real(tmp_path)
    fs = PosixFilesystemPort()
    base = _ok(resolve_eval_base_dir(fs, preferred=root / "base", verify_ancestors=False))
    layout = _ok(create_trial_layout(fs, base, "trial-order-1"))
    sessions = layout.harness_home / "sessions"
    sessions.mkdir(parents=True)

    primary_rollout = _jsonl(
        {"type": "session_meta", "payload": {"id": "thr-primary"}},
        {"type": "turn_context", "payload": {"model": "gpt-5.4-primary"}},
        {
            "type": "response_item",
            "payload": {
                "type": "reasoning",
                "id": "rs_prim",
                "summary": [{"type": "summary_text", "text": "Primary plan"}],
            },
        },
        {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "Primary answer"}],
            },
        },
        {
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {
                    "total_token_usage": {
                        "input_tokens": 100,
                        "output_tokens": 30,
                        "reasoning_output_tokens": 9,
                    }
                },
            },
        },
    )
    secondary_rollout = _jsonl(
        {"type": "session_meta", "payload": {"id": "thr-child"}},
        {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "Child answer"}],
            },
        },
        {
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {"total_token_usage": {"input_tokens": 20, "output_tokens": 5}},
            },
        },
    )
    _ = (sessions / primary_name).write_text(primary_rollout, encoding="utf-8")
    _ = (sessions / secondary_name).write_text(secondary_rollout, encoding="utf-8")
    stdout = _jsonl(
        {"type": "thread.started", "thread_id": "thr-primary"},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "Primary answer"}},
        {"type": "turn.completed", "usage": {"input_tokens": 100, "output_tokens": 30}},
    )
    observed = FusionInput(
        layout=layout,
        plan=cast("TrialPlan", None),
        result=_sub_res(stdout),
    )
    ident = TrialIdentity(
        parse_campaign_id("camp-ord"), parse_arm_id("arm-a"), parse_task_id("task-1"), "codex"
    )
    fused = _ok(fuse_headless_trial(observed, ident, "subscription", (10, 20), (), SecretVault()))
    assert (
        fused.input_tokens,
        fused.output_tokens,
        fused.reasoning_tokens,
        fused.observed_model,
        fused.final_output_text,
    ) == (Some(100), Some(30), Some(9), Some("gpt-5.4-primary"), Some("Primary answer"))
    assert "codex_rollout:foreign_session_ignored x1" in fused.diagnostics
    assert len([s for s in fused.spans if s.span_kind == "chat"]) == 1


@pytest.mark.parametrize(
    ("name_a", "name_b"),
    [("rollout-a.jsonl", "rollout-b.jsonl"), ("rollout-z.jsonl", "rollout-a.jsonl")],
)
def test_codex_rollout_rejects_mismatched_session_and_ambiguous_ties(
    tmp_path: Path, name_a: str, name_b: str
) -> None:
    """SOL-3/QA-3: Mismatched session IDs never adopt foreign data; equal ties never flip A/B."""
    root = _real(tmp_path)
    fs = PosixFilesystemPort()
    base = _ok(resolve_eval_base_dir(fs, preferred=root / "base", verify_ancestors=False))
    ident = TrialIdentity(
        parse_campaign_id("camp-tie"), parse_arm_id("arm-a"), parse_task_id("task-1"), "codex"
    )

    # 1. Conflicting session_id only -> foreign rollout excluded, session_mismatch logged.
    lay1 = _ok(create_trial_layout(fs, base, f"trial-mis-{name_a[:9]}"))
    (lay1.harness_home / "sessions").mkdir(parents=True)
    _ = (lay1.harness_home / "sessions" / name_a).write_text(
        _jsonl(
            {"type": "session_meta", "payload": {"id": "thr-foreign"}},
            {
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {"total_token_usage": {"input_tokens": 999, "output_tokens": 88}},
                },
            },
        ),
        encoding="utf-8",
    )
    obs1 = FusionInput(
        layout=lay1,
        plan=cast("TrialPlan", None),
        result=_sub_res(
            _jsonl(
                {"type": "thread.started", "thread_id": "thr-mine"},
                {"type": "turn.completed", "usage": {"input_tokens": 12, "output_tokens": 3}},
            )
        ),
    )
    f1 = _ok(fuse_headless_trial(obs1, ident, "subscription", (10, 20), (), SecretVault()))
    assert (f1.input_tokens, f1.output_tokens) == (Some(12), Some(3))
    assert "codex_rollout:session_mismatch x1" in f1.diagnostics

    # 2. Equal-ranked ID-less rollouts with no stdout answer -> ambiguous in BOTH filename orders.
    lay2 = _ok(create_trial_layout(fs, base, f"trial-tie-{name_a[:9]}"))
    (lay2.harness_home / "sessions").mkdir(parents=True)
    for fname, ans in ((name_a, "Answer A"), (name_b, "Answer B")):
        _ = (lay2.harness_home / "sessions" / fname).write_text(
            _jsonl(
                {
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": ans}],
                    },
                }
            ),
            encoding="utf-8",
        )
    obs2 = FusionInput(
        layout=lay2,
        plan=cast("TrialPlan", None),
        result=_sub_res(),
    )
    f2 = _ok(fuse_headless_trial(obs2, ident, "subscription", (10, 20), (), SecretVault()))
    assert (f2.final_output_text, "codex_rollout:ambiguous_rollout x1" in f2.diagnostics) == (
        NOTHING,
        True,
    )

    # 3. QA-3: Equal positive correlation scores with different lengths still report ambiguity.
    lay3 = _ok(create_trial_layout(fs, base, f"trial-pos-{name_a[:9]}"))
    (lay3.harness_home / "sessions").mkdir(parents=True)
    short_doc = _jsonl(
        {"type": "turn_context", "payload": {"model": "gpt-5.4"}},
        {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "Short A"}],
            },
        },
    )
    long_doc = _jsonl(
        {"type": "turn_context", "payload": {"model": "gpt-5.4"}},
        {"type": "event_msg", "payload": {"type": "agent_reasoning", "text": "Step 1"}},
        {"type": "event_msg", "payload": {"type": "agent_reasoning", "text": "Step 2"}},
        {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "Long B"}],
            },
        },
    )
    _ = (lay3.harness_home / "sessions" / name_a).write_text(short_doc, encoding="utf-8")
    _ = (lay3.harness_home / "sessions" / name_b).write_text(long_doc, encoding="utf-8")
    obs3 = FusionInput(
        layout=lay3,
        plan=cast("TrialPlan", None),
        result=_sub_res(_jsonl({"type": "turn.started", "model": "gpt-5.4"})),
    )
    f3 = _ok(fuse_headless_trial(obs3, ident, "subscription", (10, 20), (), SecretVault()))
    assert (f3.final_output_text, "codex_rollout:ambiguous_rollout x1" in f3.diagnostics) == (
        NOTHING,
        True,
    )


def test_codex_reconciliation_preserves_unmatched_and_failed_calls_and_distinct_scrubbed_ids() -> (
    None
):
    """SOL-4/SOL-7/QA-5/QA-13: Reconcile calls, preserve same-source & distinct scrubbed IDs."""
    vault = SecretVault()
    id_a, id_b, raw_sess = "SECRET_ID_ALPHA_111", "SECRET_ID_BETA_222", "SECRET_SESS_XYZ_999"
    vault.register_exact_secrets((id_a, id_b, raw_sess))

    stream = _jsonl(
        {"type": "thread.started", "thread_id": raw_sess},
        {
            "type": "item.completed",
            "item": {
                "id": "item_fail",
                "type": "command_execution",
                "command": "false",
                "exit_code": 1,
                "status": "completed",
            },
        },
        {
            "type": "item.completed",
            "item": {
                "id": "item_extra",
                "type": "web_search",
                "query": "artagon",
                "status": "failed",
            },
        },
        {"type": "item.completed", "item": {"id": id_a, "type": "reasoning", "text": "Plan A"}},
    )
    rollout = _jsonl(
        {"type": "session_meta", "payload": {"id": raw_sess}},
        {
            "type": "response_item",
            "payload": {
                "type": "reasoning",
                "id": id_a,
                "summary": [{"type": "summary_text", "text": "Plan A"}],
            },
        },
        {
            "type": "response_item",
            "payload": {
                "type": "reasoning",
                "id": id_b,
                "summary": [{"type": "summary_text", "text": "Plan B"}],
            },
        },
        {"type": "event_msg", "payload": {"type": "agent_reasoning", "text": "Repeated note"}},
        {"type": "event_msg", "payload": {"type": "agent_reasoning", "text": "Repeated note"}},
        {
            "type": "response_item",
            "payload": {
                "type": "function_call",
                "call_id": "call_shell",
                "name": "exec",
                "arguments": "false",
            },
        },
        {
            "type": "response_item",
            "payload": {"type": "function_call_output", "call_id": "call_shell", "output": "done"},
        },
        {
            "type": "response_item",
            "payload": {
                "type": "function_call",
                "call_id": "call_json_err",
                "name": "exec",
                "arguments": "cat missing",
            },
        },
        {
            "type": "response_item",
            "payload": {
                "type": "function_call_output",
                "call_id": "call_json_err",
                "output": json.dumps({"output": "err", "metadata": {"exit_code": 2}}),
            },
        },
    )
    s_tx = _ok(decode_codex_exec(stream, vault))
    r_tx = _ok(decode_codex_rollout(rollout, vault))
    # QA-13: opaque session_id correlates across stream & rollout with zero secret leak.
    assert s_tx.session_id == r_tx.session_id
    assert s_tx.session_id.is_some()
    assert raw_sess not in s_tx.model_dump_json()
    assert raw_sess not in r_tx.model_dump_json()

    merged = _ok(merge_codex_transcripts(s_tx, r_tx))
    # SOL-4: matched call_shell keeps stream's error status; call_json_err detects metadata exit 2;
    # unmatched stream web_search survives.
    assert [(c.tool_use_id, c.tool_name, c.status) for c in merged.tool_calls] == [
        (Some("call_shell"), "exec", "error"),
        (Some("call_json_err"), "exec", "error"),
        (Some("item_extra"), "web_search", "error"),
    ]
    # QA-5 & SOL-7: id_a merged once across stream/rollout, id_b stayed distinct, both ID-less kept.
    assert [r.text for r in merged.reasoning_items] == [
        Some("Plan A"),
        Some("Plan B"),
        Some("Repeated note"),
        Some("Repeated note"),
    ]
    assert merged.reasoning_items[0].item_id != merged.reasoning_items[1].item_id
    dumped = merged.model_dump_json()
    assert id_a not in dumped
    assert id_b not in dumped


@pytest.mark.parametrize(
    ("otel_attrs", "tx_usage", "expected_in", "expected_out"),
    [
        pytest.param(
            {"gen_ai.operation.name": "chat", "gen_ai.usage.input_tokens": 80},
            {"input_tokens": 50, "output_tokens": 25, "reasoning_output_tokens": 17},
            80,
            25,
            id="otel-input-only-fills-output-from-tx",
        ),
        pytest.param(
            {"gen_ai.operation.name": "chat", "gen_ai.usage.output_tokens": 40},
            {"input_tokens": 60, "output_tokens": 10, "reasoning_output_tokens": 11},
            60,
            40,
            id="otel-output-only-fills-input-from-tx",
        ),
    ],
)
def test_mixed_otel_partial_counters_and_hook_hmac_and_non_ascii_tags(
    tmp_path: Path,
    otel_attrs: dict[str, object],
    tx_usage: dict[str, int],
    expected_in: int,
    expected_out: int,
) -> None:
    """SOL-6/SOL-10/QA-12/R2-1: Independent OTel/tx counters + HMAC on both hook files + non-ASCII."""
    root = _real(tmp_path)
    fs = PosixFilesystemPort()
    base = _ok(resolve_eval_base_dir(fs, preferred=root / "base", verify_ancestors=False))
    layout = _ok(create_trial_layout(fs, base, "trial-mix-1"))
    sessions = layout.harness_home / "sessions"
    sessions.mkdir(parents=True)
    _ = (sessions / "rollout-1.jsonl").write_text(
        _jsonl(
            {
                "type": "event_msg",
                "payload": {"type": "token_count", "info": {"total_token_usage": tx_usage}},
            }
        ),
        encoding="utf-8",
    )
    span_rec = {
        "resourceSpans": [
            {
                "scopeSpans": [
                    {
                        "spans": [
                            {
                                "traceId": "aa" * 16,
                                "spanId": "bb" * 8,
                                "name": "chat gpt",
                                "startTimeUnixNano": "1000",
                                "endTimeUnixNano": "2000",
                                "attributes": otel_attrs,
                            }
                        ]
                    }
                ]
            }
        ]
    }
    _ = (layout.trace / "otel-spans.jsonl").write_text(json.dumps(span_rec) + "\n", "utf-8")

    # R2-1 & QA-12: Signed fallback frame spoofing transport="unix_socket" gets stamped "hmac_append";
    # non-ASCII tag fails cleanly without TypeError; unsigned hook-events.jsonl frame is rejected.
    key_hex = bytes(range(32)).hex()
    valid_body: dict[str, object] = {
        "trial_id": "trial-mix-1",
        "event_name": "SessionStart",
        "transport": "unix_socket",
        "recv_wall_ns": 1_500,
        "recv_mono_ns": 10,
        "payload": {},
    }
    canonical = json.dumps(valid_body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    valid_frame = {
        **valid_body,
        "hmac_sha256": hmac.digest(bytes(range(32)), canonical, "sha256").hex(),
    }
    non_ascii_tag = {**valid_body, "event_name": "BadUnicode", "hmac_sha256": "é" * 64}
    _ = (layout.trace / "hook-fallback.jsonl").write_text(
        _jsonl(valid_frame, non_ascii_tag), encoding="utf-8"
    )
    _ = (layout.trace / "hook-events.jsonl").write_text(
        _jsonl({**valid_body, "event_name": "ForgedUnsignedSocket"}), encoding="utf-8"
    )

    observed = FusionInput(
        layout=layout,
        plan=cast("TrialPlan", None),
        result=_sub_res(),
        hook_hmac_key_hex=key_hex,
    )
    ident = TrialIdentity(
        parse_campaign_id("camp-mix"), parse_arm_id("arm-a"), parse_task_id("task-1"), "codex"
    )
    fused = _ok(
        fuse_headless_trial(observed, ident, "subscription", (1000, 2000), (), SecretVault())
    )
    assert (fused.input_tokens, fused.output_tokens, fused.usage_complete) == (
        Some(expected_in),
        Some(expected_out),
        True,
    )
    assert [(e.event_name, e.transport) for e in fused.hook_events] == [
        ("SessionStart", "hmac_append")
    ]
    assert "hook_fallback:hmac_invalid x1" in fused.diagnostics
    assert "hook_events:hmac_invalid x1" in fused.diagnostics


@pytest.mark.parametrize(
    ("usage_content", "expected_faults", "expect_degraded"),
    [
        pytest.param(None, set(), False, id="absent-usage"),
        pytest.param("", {"copilot_usage:malformed_json x1"}, True, id="empty-usage"),
        pytest.param("  \n\t ", {"copilot_usage:malformed_json x1"}, True, id="whitespace-usage"),
        pytest.param("{not-json", {"copilot_usage:malformed_json x1"}, True, id="malformed-usage"),
    ],
)
def test_copilot_usage_absent_vs_blank_vs_malformed_diagnostics(
    tmp_path: Path,
    usage_content: str | None,
    expected_faults: set[str],
    expect_degraded: bool,
) -> None:
    """QA-6: Absent optional usage.json emits 0 faults; empty/whitespace/malformed emits 1 fault."""
    root = _real(tmp_path)
    fs = PosixFilesystemPort()
    base = _ok(resolve_eval_base_dir(fs, preferred=root / "base", verify_ancestors=False))
    layout = _ok(create_trial_layout(fs, base, "trial-usage-1"))
    if usage_content is not None:
        _ = (layout.trace / "usage.json").write_text(usage_content, encoding="utf-8")
    observed = FusionInput(
        layout=layout,
        plan=cast("TrialPlan", None),
        result=_sub_res(_jsonl({"type": "assistant.message", "data": {"content": "ok"}})),
    )
    ident = TrialIdentity(
        parse_campaign_id("camp-mal"), parse_arm_id("arm-a"), parse_task_id("task-1"), "copilot"
    )
    fused = _ok(fuse_headless_trial(observed, ident, "subscription", (10, 20), (), SecretVault()))
    assert (fused.final_output_text, set(fused.diagnostics)) == (Some("ok"), expected_faults)
    assert any(s.span_id == "degraded-trial-usage-1" for s in fused.spans) is expect_degraded


def test_mixed_valid_and_malformed_rollout_and_metrics_emit_counted_diagnostics(
    tmp_path: Path,
) -> None:
    """QA-6: Mixed valid + malformed Codex rollout & OTel metrics preserve valid data + faults."""
    root = _real(tmp_path)
    fs = PosixFilesystemPort()
    base = _ok(resolve_eval_base_dir(fs, preferred=root / "base", verify_ancestors=False))
    layout = _ok(create_trial_layout(fs, base, "trial-rollmal-1"))
    sessions = layout.harness_home / "sessions"
    sessions.mkdir(parents=True)
    _ = (sessions / "rollout-1.jsonl").write_text(
        "{bad-rollout-line\n"
        + _jsonl(
            {
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {"total_token_usage": {"input_tokens": 44, "output_tokens": 11}},
                },
            }
        ),
        encoding="utf-8",
    )
    valid_metric = {
        "resourceMetrics": [
            {
                "scopeMetrics": [
                    {
                        "metrics": [
                            {
                                "name": "gen_ai.client.cost.usage",
                                "sum": {
                                    "aggregationTemporality": 1,
                                    "dataPoints": [{"asDouble": 0.25}],
                                },
                            }
                        ]
                    }
                ]
            }
        ]
    }
    _ = (layout.trace / "otel-metrics.jsonl").write_text(
        "{bad-metric-line\n" + json.dumps(valid_metric) + "\n", encoding="utf-8"
    )
    observed = FusionInput(
        layout=layout,
        plan=cast("TrialPlan", None),
        result=_sub_res(),
    )
    ident = TrialIdentity(
        parse_campaign_id("camp-rm"), parse_arm_id("arm-a"), parse_task_id("task-1"), "codex"
    )
    fused = _ok(fuse_headless_trial(observed, ident, "subscription", (10, 20), (), SecretVault()))
    assert (fused.input_tokens, fused.output_tokens, fused.cost_usd) == (
        Some(44),
        Some(11),
        Some(0.25),
    )
    assert set(fused.diagnostics) == {
        "codex_rollout:skipped_line x1",
        "otel_metric:malformed_json x1",
    }
    assert all(_FAULT_NAME.fullmatch(entry.split(" x")[0]) for entry in fused.diagnostics)
    assert sum(1 for s in fused.spans if s.span_id == "degraded-trial-rollmal-1") == 1


def test_two_pass_codex_merge_and_otel_aux_span_completeness_and_u2028_hooks(
    tmp_path: Path,
) -> None:
    """SOL-4/SOL-6/SOL-7/R3-1: Two-pass merge, aux span completeness, and U+2028 JSONL hooks."""
    from artagon_eval_core.shell.transcript.otel_reducer import reduce_otel

    vault = SecretVault()
    s_tx = _ok(
        decode_codex_exec(
            _jsonl(
                {"type": "item.completed", "item": {"type": "reasoning", "text": "Same"}},
                {
                    "type": "item.completed",
                    "item": {"id": "rs_exact", "type": "reasoning", "text": "Same"},
                },
                {
                    "type": "item.completed",
                    "item": {
                        "id": "item_a",
                        "type": "command_execution",
                        "command": "cmd-fail-1",
                        "exit_code": 1,
                        "status": "completed",
                    },
                },
                {
                    "type": "item.completed",
                    "item": {
                        "id": "item_b",
                        "type": "command_execution",
                        "command": "cmd-fail-2",
                        "exit_code": 1,
                        "status": "completed",
                    },
                },
            ),
            vault,
        )
    )
    r_tx = _ok(
        decode_codex_rollout(
            _jsonl(
                {
                    "type": "response_item",
                    "payload": {
                        "type": "reasoning",
                        "id": "rs_exact",
                        "summary": [{"type": "summary_text", "text": "Same"}],
                        "encrypted_content": "enc",
                    },
                },
                {
                    "type": "response_item",
                    "payload": {
                        "type": "function_call",
                        "call_id": "call_ok_1",
                        "name": "exec",
                        "arguments": "ok-1",
                    },
                },
                {
                    "type": "response_item",
                    "payload": {
                        "type": "function_call_output",
                        "call_id": "call_ok_1",
                        "output": "ok",
                    },
                },
                {
                    "type": "response_item",
                    "payload": {
                        "type": "function_call",
                        "call_id": "call_ok_2",
                        "name": "exec",
                        "arguments": "ok-2",
                    },
                },
                {
                    "type": "response_item",
                    "payload": {
                        "type": "function_call_output",
                        "call_id": "call_ok_2",
                        "output": "ok",
                    },
                },
            ),
            vault,
        )
    )
    merged = _ok(merge_codex_transcripts(s_tx, r_tx))
    assert [(r.item_id, r.encrypted_present) for r in merged.reasoning_items] == [
        (Some("rs_exact"), True),
        (NOTHING, False),
    ]
    assert [(c.tool_use_id, c.status) for c in merged.tool_calls] == [
        (Some("call_ok_1"), "ok"),
        (Some("call_ok_2"), "ok"),
        (Some("item_a"), "error"),
        (Some("item_b"), "error"),
    ]

    aux_span = {
        "resourceSpans": [
            {
                "scopeSpans": [
                    {
                        "spans": [
                            {
                                "traceId": "aa" * 16,
                                "spanId": "bb" * 8,
                                "name": "chat aux",
                                "startTimeUnixNano": "10",
                                "endTimeUnixNano": "20",
                                "attributes": {
                                    "gen_ai.operation.name": "chat",
                                    "gen_ai.usage.cache_read_input_tokens": 5,
                                },
                            }
                        ]
                    }
                ]
            }
        ]
    }
    unpaired_m1 = {
        "resourceMetrics": [
            {
                "scopeMetrics": [
                    {
                        "metrics": [
                            {
                                "name": "gen_ai.client.token.usage",
                                "sum": {
                                    "aggregationTemporality": 1,
                                    "dataPoints": [
                                        {
                                            "attributes": {"gen_ai.token.type": "input"},
                                            "asInt": 100,
                                            "startTimeUnixNano": "10",
                                            "timeUnixNano": "20",
                                        },
                                        {
                                            "attributes": {"gen_ai.token.type": "output"},
                                            "asInt": 40,
                                            "startTimeUnixNano": "10",
                                            "timeUnixNano": "20",
                                        },
                                    ],
                                },
                            }
                        ]
                    }
                ]
            }
        ]
    }
    unpaired_m2 = {
        "resourceMetrics": [
            {
                "scopeMetrics": [
                    {
                        "metrics": [
                            {
                                "name": "gen_ai.client.token.usage",
                                "sum": {
                                    "aggregationTemporality": 1,
                                    "dataPoints": [
                                        {
                                            "attributes": {"gen_ai.token.type": "input"},
                                            "asInt": 80,
                                            "startTimeUnixNano": "20",
                                            "timeUnixNano": "30",
                                        }
                                    ],
                                },
                            }
                        ]
                    }
                ]
            }
        ]
    }
    summary = _ok(reduce_otel((aux_span, unpaired_m1, unpaired_m2), vault))
    assert (summary.usage.cache_read_tokens, summary.usage_complete) == (Some(5), False)

    root = _real(tmp_path)
    fs = PosixFilesystemPort()
    base = _ok(resolve_eval_base_dir(fs, preferred=root / "base", verify_ancestors=False))
    layout = _ok(create_trial_layout(fs, base, "trial-u2028"))
    key_hex = bytes(range(32)).hex()
    body: dict[str, object] = {
        "trial_id": "trial-u2028",
        "event_name": "PostToolUse",
        "transport": "hmac_append",
        "recv_wall_ns": 1_500,
        "recv_mono_ns": 10,
        "payload": {"note": "line1\u2028line2"},
    }
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )
    signed = {**body, "hmac_sha256": hmac.digest(bytes(range(32)), canonical, "sha256").hex()}
    _ = (layout.trace / "hook-fallback.jsonl").write_text(
        json.dumps(signed, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    obs = FusionInput(
        layout=layout,
        plan=cast("TrialPlan", None),
        result=_sub_res(),
        hook_hmac_key_hex=key_hex,
    )
    ident = TrialIdentity(
        parse_campaign_id("camp-u"), parse_arm_id("arm-a"), parse_task_id("task-1"), "codex"
    )
    fused = _ok(fuse_headless_trial(obs, ident, "subscription", (10, 20), (), SecretVault()))
    assert ([e.event_name for e in fused.hook_events], fused.diagnostics) == (["PostToolUse"], ())


@pytest.mark.parametrize("reverse_stream", [False, True], ids=["id-second", "id-first"])
def test_codex_exact_id_reserved_before_args_and_mutual_reasoning_uniqueness(
    reverse_stream: bool,
) -> None:
    """SOL-4/R4-QA-1/SOL-7: Exact ID beats arg match in both orders; conflicting shell kept."""
    vault = SecretVault()
    # 1. R4-QA-1: item_a(error, cmd='x') and call_x(ok, cmd='x') vs rollout call_x(ok, cmd='x').
    ev_item: dict[str, object] = {
        "type": "item.completed",
        "item": {
            "id": "item_a",
            "type": "command_execution",
            "command": "x",
            "exit_code": 1,
            "status": "completed",
        },
    }
    ev_exact: dict[str, object] = {
        "type": "item.completed",
        "item": {
            "id": "call_x",
            "type": "command_execution",
            "command": "x",
            "exit_code": 0,
            "status": "completed",
        },
    }
    stream_events = (ev_exact, ev_item) if reverse_stream else (ev_item, ev_exact)
    s_tx = _ok(decode_codex_exec(_jsonl(*stream_events), vault))
    r_tx = _ok(
        decode_codex_rollout(
            _jsonl(
                {
                    "type": "response_item",
                    "payload": {
                        "type": "function_call",
                        "call_id": "call_x",
                        "name": "exec",
                        "arguments": "x",
                    },
                },
                {
                    "type": "response_item",
                    "payload": {
                        "type": "function_call_output",
                        "call_id": "call_x",
                        "output": "ok",
                    },
                },
            ),
            vault,
        )
    )
    merged = _ok(merge_codex_transcripts(s_tx, r_tx))
    assert [(c.tool_use_id, c.status) for c in merged.tool_calls] == [
        (Some("call_x"), "ok"),
        (Some("item_a"), "error"),
    ]

    # 2. SOL-4: Failed stream shell with different args NEVER collapses into completed rollout ok.
    s_fail = _ok(
        decode_codex_exec(
            _jsonl(
                {
                    "type": "item.completed",
                    "item": {
                        "id": "item_bad",
                        "type": "command_execution",
                        "command": "bad-cmd",
                        "exit_code": 1,
                        "status": "completed",
                    },
                }
            ),
            vault,
        )
    )
    r_ok = _ok(
        decode_codex_rollout(
            _jsonl(
                {
                    "type": "response_item",
                    "payload": {
                        "type": "function_call",
                        "call_id": "call_good",
                        "name": "exec",
                        "arguments": "good-cmd",
                    },
                },
                {
                    "type": "response_item",
                    "payload": {
                        "type": "function_call_output",
                        "call_id": "call_good",
                        "output": "ok",
                    },
                },
            ),
            vault,
        )
    )
    m_shell = _ok(merge_codex_transcripts(s_fail, r_ok))
    assert [(c.tool_use_id, c.status) for c in m_shell.tool_calls] == [
        (Some("call_good"), "ok"),
        (Some("item_bad"), "error"),
    ]

    # 3. SOL-7: Two distinct stream items sharing one anonymous rollout item stay separate (order-free).
    r_one = _ok(
        decode_codex_rollout(
            _jsonl(
                {
                    "type": "response_item",
                    "payload": {
                        "type": "reasoning",
                        "summary": [{"type": "summary_text", "text": "Shared"}],
                        "encrypted_content": "enc",
                    },
                }
            ),
            vault,
        )
    )
    r_items = (
        {"type": "item.completed", "item": {"id": "rs_2", "type": "reasoning", "text": "Shared"}},
        {"type": "item.completed", "item": {"id": "rs_1", "type": "reasoning", "text": "Shared"}},
    )
    s_two = _ok(
        decode_codex_exec(_jsonl(*(reversed(r_items) if reverse_stream else r_items)), vault)
    )
    m_reason = _ok(merge_codex_transcripts(s_two, r_one))
    assert len(m_reason.reasoning_items) == 3
    assert sum(1 for r in m_reason.reasoning_items if r.encrypted_present) == 1
    assert all(not r.encrypted_present for r in m_reason.reasoning_items if r.item_id.is_some())


def test_anchored_rollout_discovery_rejects_symlinked_harness_home_and_rollout(
    tmp_path: Path,
) -> None:
    root = _real(tmp_path)
    fs = PosixFilesystemPort()
    base = _ok(resolve_eval_base_dir(fs, preferred=root / "base", verify_ancestors=False))
    layout = _ok(create_trial_layout(fs, base, "trial-anchor-1"))
    outside_sessions = root / "outside-home" / "sessions"
    outside_sessions.mkdir(parents=True)
    _ = (outside_sessions / "rollout-outside.jsonl").write_text(
        _jsonl(
            {
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {"total_token_usage": {"input_tokens": 99}},
                },
            }
        ),
        encoding="utf-8",
    )
    layout.harness_home.rmdir()
    os.symlink(root / "outside-home", layout.harness_home)
    observed = FusionInput(
        layout=layout,
        plan=cast("TrialPlan", None),
        result=SubprocessResult(
            returncode=0, stdout="", stderr="", timed_out=False, duration_ms=1.0
        ),
    )
    ident = TrialIdentity(
        parse_campaign_id("camp-anc"), parse_arm_id("arm-a"), parse_task_id("task-1"), "codex"
    )
    fused = _ok(fuse_headless_trial(observed, ident, "subscription", (10, 20), (), SecretVault()))
    assert fused.input_tokens == NOTHING


# ---------------------------------------------- Hypothesis property tests


_SAFE_TOKEN = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789",
    min_size=12,
    max_size=24,
)
_OPT_TOKENS = st.one_of(st.none(), st.integers(min_value=0, max_value=100_000))


def _usage_dict(in_tok: int | None, out_tok: int | None, reason_tok: int | None) -> dict[str, int]:
    pairs = (
        ("input_tokens", in_tok),
        ("output_tokens", out_tok),
        ("reasoning_output_tokens", reason_tok),
    )
    return {k: v for k, v in pairs if v is not None}


def _pick_opt(primary: int | None, fallback: int | None) -> Some[int] | object:
    if primary is not None:
        return Some(primary)
    return Some(fallback) if fallback is not None else NOTHING


def _assert_clean_reasoning_dump(dump: str, canary: str, blob: str) -> None:
    assert canary not in dump
    assert blob not in dump


@pytest.mark.property
@example(
    canary_body="ABCDEFGHIJKL",
    encrypted_blob="ZYXWVUTSRQPO",
    prefix_len=MAX_REASONING_TEXT_CHARS - 6,
)
@example(
    canary_body="ABCDEFGHIJKL",
    encrypted_blob="ZYXWVUTSRQPO",
    prefix_len=MAX_REASONING_TEXT_CHARS,
)
@given(
    canary_body=_SAFE_TOKEN,
    encrypted_blob=_SAFE_TOKEN,
    prefix_len=st.integers(
        min_value=MAX_REASONING_TEXT_CHARS - 20, max_value=MAX_REASONING_TEXT_CHARS + 20
    ),
)
def test_property_reasoning_scrubs_boundary_canary_item_id_and_hides_blobs(
    canary_body: str, encrypted_blob: str, prefix_len: int
) -> None:
    canary, blob = f"TOK_{canary_body}_END", f"ENC_{encrypted_blob}_BLOB"
    vault = SecretVault()
    vault.register_exact_secrets((canary,))
    body = ("a" * prefix_len) + canary + " tail"
    expected_text = (("a" * prefix_len) + "[REDACTED_SECRET] tail")[:MAX_REASONING_TEXT_CHARS]

    codex_raw = _jsonl(
        {
            "type": "response_item",
            "payload": {
                "type": "reasoning",
                "id": f"rs_{canary}",
                "summary": [{"type": "summary_text", "text": body}],
                "encrypted_content": blob,
            },
        }
    )
    claude_raw = _jsonl(
        {
            "type": "assistant",
            "message": {
                "content": [
                    {"type": "thinking", "id": f"th_{canary}", "thinking": body, "signature": blob},
                    {"type": "redacted_thinking", "data": blob},
                    {"type": "thinking", "id": "th_plain", "thinking": body},
                ]
            },
        }
    )
    c_dec = _ok(decode_codex_rollout(codex_raw, vault))
    cl_dec = _ok(decode_claude(claude_raw, vault))
    assert [(r.text, r.encrypted_present) for r in c_dec.reasoning_items] == [
        (Some(expected_text), True)
    ]
    assert [(r.text, r.encrypted_present) for r in cl_dec.reasoning_items] == [
        (Some(expected_text), True),
        (NOTHING, True),
        (Some(expected_text), False),
    ]
    _assert_clean_reasoning_dump(c_dec.model_dump_json(), canary, blob)
    _assert_clean_reasoning_dump(cl_dec.model_dump_json(), canary, blob)


@pytest.mark.property
@given(
    s_in=_OPT_TOKENS,
    s_out=_OPT_TOKENS,
    s_reason=_OPT_TOKENS,
    r_in=_OPT_TOKENS,
    r_out=_OPT_TOKENS,
    r_reason=_OPT_TOKENS,
)
def test_property_merge_codex_usage_fills_absent_stream_fields_from_rollout(
    s_in: int | None,
    s_out: int | None,
    s_reason: int | None,
    r_in: int | None,
    r_out: int | None,
    r_reason: int | None,
) -> None:
    vault = SecretVault()
    stream_usage = _usage_dict(s_in, s_out, s_reason)
    rollout_usage = _usage_dict(r_in, r_out, r_reason)
    s_tx = _ok(
        decode_codex_exec(
            _jsonl({"type": "turn.completed", "usage": stream_usage}) if stream_usage else "", vault
        )
    )
    r_tx = _ok(
        decode_codex_rollout(
            _jsonl(
                {
                    "type": "event_msg",
                    "payload": {
                        "type": "token_count",
                        "info": {"total_token_usage": rollout_usage},
                    },
                }
            )
            if rollout_usage
            else "",
            vault,
        )
    )
    merged = _ok(merge_codex_transcripts(s_tx, r_tx))
    expected = DecodedUsage.model_validate(
        {
            "input_tokens": _pick_opt(s_in, r_in),
            "output_tokens": _pick_opt(s_out, r_out),
            "reasoning_tokens": _pick_opt(s_reason, r_reason),
        }
    )
    assert merged.usage == expected


@pytest.mark.parametrize("stream_first", ["rs_a", "rs_b"])
def test_codex_reasoning_merge_anonymous_rollout_with_unrelated_stream_both_orders(
    stream_first: str,
) -> None:
    """R5-QA-1: Anonymous rollout item merges once with matching stream item in BOTH orders."""
    vault = SecretVault()
    rollout = (
        DecodedReasoning(
            item_id=NOTHING,
            kind="summary",
            text=Some(vault.scrub("Step A")),
            encrypted_present=True,
            source_format="codex_rollout",
        ),
    )
    item_a = DecodedReasoning(
        item_id=Some(vault.scrub("rs_a")),
        kind="summary",
        text=Some(vault.scrub("Step A")),
        encrypted_present=False,
        source_format="codex_exec",
    )
    item_b = DecodedReasoning(
        item_id=Some(vault.scrub("rs_b")),
        kind="summary",
        text=Some(vault.scrub("Step B")),
        encrypted_present=False,
        source_format="codex_exec",
    )
    stream = (item_a, item_b) if stream_first == "rs_a" else (item_b, item_a)
    merged = merge_codex_reasoning(rollout, stream)
    assert [(r.item_id, r.text, r.encrypted_present) for r in merged] == [
        (Some("rs_a"), Some("Step A"), True),
        (Some("rs_b"), Some("Step B"), False),
    ]


def test_codex_reconciliation_disjoint_tools_and_failed_shell_stay_distinct() -> None:
    """SOL-4: Disjoint non-shell tools with identical args and conflicting failed shell stay split."""
    vault = SecretVault()
    empty_args = HashTrieMap({"q": vault.scrub("same")})
    # 1. Disjoint tools with identical unique args must NOT merge.
    s_disjoint = (
        DecodedToolCall(
            tool_use_id=Some(vault.scrub("item_1")),
            tool_name="web_search",
            status="ok",
            arguments=empty_args,
        ),
    )
    r_disjoint = (
        DecodedToolCall(
            tool_use_id=Some(vault.scrub("call_1")),
            tool_name="read_file",
            status="ok",
            arguments=empty_args,
        ),
    )
    kept_disjoint = reconcile_codex_tool_calls(s_disjoint, r_disjoint)
    assert [(c.tool_use_id, c.tool_name) for c in kept_disjoint] == [
        (Some("call_1"), "read_file"),
        (Some("item_1"), "web_search"),
    ]

    # 2. Matching pairs of different tools with identical args BOTH reconcile cleanly.
    s_both = (
        *s_disjoint,
        DecodedToolCall(
            tool_use_id=Some(vault.scrub("item_2")),
            tool_name="read_file",
            status="error",
            arguments=empty_args,
        ),
    )
    r_both = (
        *r_disjoint,
        DecodedToolCall(
            tool_use_id=Some(vault.scrub("call_2")),
            tool_name="web_search",
            status="ok",
            arguments=empty_args,
        ),
    )
    paired_both = reconcile_codex_tool_calls(s_both, r_both)
    assert [(c.tool_use_id, c.tool_name, c.status) for c in paired_both] == [
        (Some("call_1"), "read_file", "error"),
        (Some("call_2"), "web_search", "ok"),
    ]

    # 3. Failed stream shell command never collapses into unknown rollout shell with different args.
    s_fail = (
        DecodedToolCall(
            tool_use_id=Some(vault.scrub("item_fail")),
            tool_name="shell",
            status="error",
            arguments=HashTrieMap({"command": vault.scrub("false")}),
        ),
    )
    r_other = (
        DecodedToolCall(
            tool_use_id=Some(vault.scrub("call_other")),
            tool_name="exec",
            status="unknown",
            arguments=HashTrieMap({"command": vault.scrub("echo ok")}),
        ),
    )
    kept_fail = reconcile_codex_tool_calls(s_fail, r_other)
    assert [(c.tool_use_id, c.tool_name, c.status) for c in kept_fail] == [
        (Some("call_other"), "exec", "unknown"),
        (Some("item_fail"), "shell", "error"),
    ]


def _build_scale_calls(
    vault: SecretVault, count: int, stream_count: int
) -> tuple[tuple[DecodedToolCall, ...], tuple[DecodedToolCall, ...]]:
    r_calls = tuple(
        DecodedToolCall(
            tool_use_id=Some(vault.scrub(f"call_{i}")),
            tool_name="exec",
            status="ok",
            arguments=HashTrieMap(
                {"command": vault.scrub(f"cmd_{i}" if i < count - 20 else "dup")}
            ),
        )
        for i in range(count)
    )
    s_calls = tuple(
        DecodedToolCall(
            tool_use_id=Some(vault.scrub(f"item_{i}" if i % 2 else f"call_{i}")),
            tool_name="shell",
            status="error" if i % 5 == 0 else "ok",
            arguments=HashTrieMap(
                {"command": vault.scrub(f"cmd_{i}" if i < count - 20 else "dup")}
            ),
        )
        for i in range(stream_count)
    )
    return s_calls, r_calls


def _build_scale_reasoning(
    vault: SecretVault, count: int, stream_count: int
) -> tuple[tuple[DecodedReasoning, ...], tuple[DecodedReasoning, ...]]:
    half = count // 2
    r_reason = tuple(
        DecodedReasoning(
            item_id=Some(vault.scrub(f"rs_{i}")) if i < half else NOTHING,
            kind="summary",
            text=Some(vault.scrub(f"unique_{i}" if i < half else "repeated")),
            encrypted_present=False,
            source_format="codex_rollout",
        )
        for i in range(count)
    )
    s_reason = tuple(
        DecodedReasoning(
            item_id=Some(vault.scrub(f"rs_{i}")) if i < half else NOTHING,
            kind="summary",
            text=Some(vault.scrub(f"unique_{i}" if i < half else "repeated")),
            encrypted_present=(i % 7 == 0),
            source_format="codex_exec",
        )
        for i in range(stream_count)
    )
    return r_reason, s_reason


class _CountingBucketList(list[int]):
    def __init__(self, items: list[int], counter: dict[str, int]) -> None:
        super().__init__(items)
        self._counter = counter

    def __iter__(self) -> Iterator[int]:
        for val in super().__iter__():
            self._counter["visits"] += 1
            yield val

    @overload
    def __getitem__(self, index: SupportsIndex) -> int: ...

    @overload
    def __getitem__(self, index: slice) -> list[int]: ...

    def __getitem__(self, index: SupportsIndex | slice) -> int | list[int]:
        self._counter["visits"] += 1
        return super().__getitem__(index)


def test_codex_reconciliation_linear_scale_on_large_inputs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R5-1/R6-QA-1: Linear candidate-visit counts, stream evidence transfer, exact multiplicity."""
    import artagon_eval_core.shell.transcript.codex_merge as cm

    vault = SecretVault()
    orig_ids_compat = cm._ids_compatible
    orig_index_text = cm._index_rollout_text
    work: dict[str, int] = {"compat": 0, "visits": 0}

    def _count_compat(r: DecodedToolCall, s: DecodedToolCall) -> bool:
        work["compat"] += 1
        return orig_ids_compat(r, s)

    def _wrapped_index_text(
        out: list[DecodedReasoning], rollout_len: int, consumed: set[int]
    ) -> dict[tuple[object, str], tuple[list[int], list[int]]]:
        raw = orig_index_text(out, rollout_len, consumed)
        return {
            cast("tuple[object, str]", k): (
                _CountingBucketList(v[0], work),
                _CountingBucketList(v[1], work),
            )
            for k, v in raw.items()
        }

    monkeypatch.setattr(cm, "_ids_compatible", _count_compat)
    monkeypatch.setattr(cm, "_index_rollout_text", _wrapped_index_text)

    ratios: list[tuple[int, int, int]] = []
    for n, m in ((100, 100), (400, 400), (500, 120)):
        work["compat"], work["visits"] = 0, 0
        s_calls, r_calls = _build_scale_calls(vault, n, m)
        r_reason, s_reason = _build_scale_reasoning(vault, n, m)
        t0 = time.perf_counter()
        merged_calls = reconcile_codex_tool_calls(s_calls, r_calls)
        merged_reason = merge_codex_reasoning(r_reason, s_reason)
        assert time.perf_counter() - t0 < 2.0
        ratios.append((n + m, work["compat"], work["visits"]))
        status_by_id = {
            str(c.tool_use_id.value): c.status for c in merged_calls if c.tool_use_id.is_some()
        }
        expected_errs = [f"call_{i}" for i in range(0, min(m, n - 20), 5)]
        assert all(status_by_id[cid] == "error" for cid in expected_errs)
        assert (status_by_id["call_1"], status_by_id["call_5"]) == ("ok", "error")
        assert len(merged_calls) >= n
        # Stream-only encrypted_present=True must merge onto rollout rs_0/rs_7 (rollout had False).
        by_rid = {str(r.item_id.value): r for r in merged_reason if r.item_id.is_some()}
        assert (by_rid["rs_0"].encrypted_present, by_rid["rs_7"].encrypted_present) == (True, True)
        assert by_rid["rs_1"].encrypted_present is False
        # Unmatched repeated anonymous reasoning items keep exact multiplicity from both sources.
        expected_repeated = (n - n // 2) + max(0, m - n // 2)
        assert sum(1 for r in merged_reason if r.text == Some("repeated")) == expected_repeated

    # Deterministic O(S+R) bound: candidate visits (iter + index) stay bounded by linear multiple.
    for total, compat_ops, bucket_visits in ratios:
        assert compat_ops <= total
        assert bucket_visits <= total
