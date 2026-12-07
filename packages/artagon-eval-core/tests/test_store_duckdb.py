"""Storage and read-only query regression tests."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import pyarrow.parquet as pq
import pytest
from expression import Some
from hypothesis import given, strategies as st

from artagon_eval_core.domain.primitives import ArmId, CampaignId, TaskId, TrialId
from artagon_eval_core.domain.trace_models import (
    TRACE_TABLE_NAMES,
    FileDiffRecord,
    FourLayerTrialTrace,
    HookEventRecord,
    McpCallRecord,
    SpanRecord,
    ToolCallRecord,
    TrialRecord,
)
from artagon_eval_core.ports.telemetry import TrialTraceSummary
from artagon_eval_core.runtime.redact import SecretVault
from artagon_eval_core.store import (
    DuckDbTraceStore,
    query_campaign_sql,
    validate_readonly_sql,
)


def _full_trace(
    trial_id: str,
    split: Literal["train", "val", "test"],
    *,
    path: str = "src/example.py",
) -> FourLayerTrialTrace:
    scope: dict[str, object] = {
        "trial_id": TrialId(trial_id),
        "campaign_id": CampaignId("campaign"),
        "arm_id": ArmId("arm"),
        "task_id": TaskId("task"),
        "harness": "claude",
    }
    trial = TrialRecord.model_validate(
        {
            **scope,
            "split": Some(split),
            "auth_mode": "subscription",
            "execution_mode": "headless",
            "status": "completed",
            "started_wall_ns": 10,
            "ended_wall_ns": 20,
            "duration_ms": 0.5,
        }
    )
    span = SpanRecord.model_validate(
        {
            **scope,
            "trace_id": "trace-1",
            "span_id": "span-1",
            "span_kind": "chat",
            "name": SecretVault().scrub("assistant response"),
            "source_layer": "otel",
            "start_wall_ns": 10,
            "end_wall_ns": 20,
            "duration_ms": 0.5,
            "status": "ok",
        }
    )
    tool_call = ToolCallRecord.model_validate(
        {
            "trial_id": TrialId(trial_id),
            "call_index": 0,
            "tool_name": "read",
            "source_layer": "transcript",
            "status": "ok",
        }
    )
    mcp_call = McpCallRecord.model_validate(
        {
            "trial_id": TrialId(trial_id),
            "server_name": "local",
            "seq": 0,
            "recv_wall_ns": 10,
            "recv_mono_ns": 11,
            "duration_ms": 0.5,
            "method": "tools/call",
            "match_tier": "exact",
            "cassette_miss": False,
            "is_error": False,
        }
    )
    file_diff = FileDiffRecord.model_validate(
        {
            "trial_id": TrialId(trial_id),
            "rel_path": path,
            "change_kind": "added",
            "after_sha256": Some("a" * 64),
        }
    )
    hook_event = HookEventRecord.model_validate(
        {
            **scope,
            "event_index": 0,
            "event_name": "tool_start",
            "recv_wall_ns": 10,
            "recv_mono_ns": 11,
        }
    )
    return FourLayerTrialTrace(
        trial=trial,
        spans=(span,),
        tool_calls=(tool_call,),
        mcp_calls=(mcp_call,),
        file_diffs=(file_diff,),
        hook_events=(hook_event,),
        final_output_text=Some(SecretVault().scrub("done")),
    )


def _summary() -> TrialTraceSummary:
    return TrialTraceSummary(
        trial_id=TrialId("summary"),
        campaign_id=CampaignId("campaign"),
        arm_id=ArmId("arm"),
        task_id=TaskId("task"),
        harness="claude",
        status="completed",
        final_output_text=Some(SecretVault().scrub("summary output")),
    )


def _rows(
    campaign_dir: Path, sql: str, *, allow_holdout: bool = False
) -> tuple[tuple[object, ...], ...]:
    result = query_campaign_sql(campaign_dir, sql, allow_holdout=allow_holdout)
    assert result.is_ok()
    return result.ok.rows


def test_compaction_writes_six_tables_and_sparse_summary(tmp_path: Path) -> None:
    store = DuckDbTraceStore(sqlite_fallback=True)
    result = store.compact_campaign(tmp_path, (_full_trace("train", "train"), _summary()))

    assert result.is_ok()
    receipt = result.ok
    assert receipt.parquet_written
    assert receipt.duckdb_written
    assert receipt.sqlite_fallback_written
    assert receipt.row_counts["trials"] == 2
    for table in TRACE_TABLE_NAMES[1:]:
        assert receipt.row_counts[table] == 1

    tables_dir = tmp_path / "tables"
    assert (tables_dir / "traces.duckdb").is_file()
    assert (tables_dir / "traces.sqlite").is_file()
    for table in TRACE_TABLE_NAMES:
        assert (tables_dir / f"{table}.parquet").is_file()

    assert _rows(
        tmp_path,
        "SELECT trial_id, split, final_output_text FROM trials ORDER BY trial_id",
        allow_holdout=True,
    ) == (("summary", None, "summary output"), ("train", "train", "done"))


def test_holdout_and_unknown_split_are_hidden_from_every_table(tmp_path: Path) -> None:
    store = DuckDbTraceStore(sqlite_fallback=True)
    result = store.compact_campaign(
        tmp_path,
        (_full_trace("train", "train"), _full_trace("holdout", "test"), _summary()),
    )
    assert result.is_ok()

    for table in TRACE_TABLE_NAMES:
        sql = f"SELECT trial_id FROM {table} ORDER BY trial_id"  # noqa: S608 - schema enum
        assert _rows(tmp_path, sql) == (("train",),)
        expected = (
            (("holdout",), ("summary",), ("train",))
            if table == "trials"
            else (("holdout",), ("train",))
        )
        assert _rows(tmp_path, sql, allow_holdout=True) == expected


def test_empty_compaction_keeps_queryable_schemas(tmp_path: Path) -> None:
    result = DuckDbTraceStore(sqlite_fallback=True).compact_campaign(tmp_path, ())
    assert result.is_ok()
    for table in TRACE_TABLE_NAMES:
        assert result.ok.row_counts[table] == 0
        assert _rows(tmp_path, f"SELECT COUNT(*) FROM {table}") == ((0,),)  # noqa: S608 - schema enum


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT trial_id FROM trials",
        "WITH visible AS (SELECT trial_id FROM trials) SELECT * FROM visible",
    ],
)
def test_readonly_sql_accepts_safe_queries(sql: str) -> None:
    assert validate_readonly_sql(sql).is_ok()


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM trials",
        "DROP TABLE trials",
        "SELECT * FROM trials; DELETE FROM trials",
        "SELECT * FROM read_parquet('/tmp/untrusted.parquet')",
        "ATTACH DATABASE '/tmp/untrusted.db' AS other",
    ],
)
def test_readonly_sql_rejects_mutation_and_external_reads(sql: str) -> None:
    assert validate_readonly_sql(sql).is_error()


def test_rejected_mutation_preserves_store(tmp_path: Path) -> None:
    result = DuckDbTraceStore().compact_campaign(tmp_path, (_full_trace("train", "train"),))
    assert result.is_ok()
    before = _rows(tmp_path, "SELECT trial_id FROM trials")

    rejected = query_campaign_sql(tmp_path, "DELETE FROM trials")
    assert rejected.is_error()
    assert _rows(tmp_path, "SELECT trial_id FROM trials") == before


def test_unsealed_file_path_is_scrubbed_before_storage(tmp_path: Path) -> None:
    canary = "alice@example.com"
    trace = _full_trace("train", "train", path=f"src/{canary}.txt")
    result = DuckDbTraceStore(sqlite_fallback=True).compact_campaign(tmp_path, (trace,))
    assert result.is_ok()

    rows = _rows(tmp_path, "SELECT rel_path FROM file_diffs")
    assert len(rows) == 1
    assert len(rows[0]) == 1
    assert isinstance(rows[0][0], str)
    assert canary not in rows[0][0]
    for table in TRACE_TABLE_NAMES:
        data = pq.read_table(result.ok.tables_dir / f"{table}.parquet")
        assert data.num_rows == 1
        assert data["redaction_applied"].to_pylist() == [True]
        assert canary not in str(data.to_pylist())


def test_failed_compaction_preserves_generation_and_write_is_confined(tmp_path: Path) -> None:
    store = DuckDbTraceStore()
    trace = _full_trace("train", "train")
    first = store.compact_campaign(tmp_path, (trace,))
    assert first.is_ok()
    assert store.compact_campaign(tmp_path, (trace, trace)).is_error()
    assert (tmp_path / "tables").resolve() == first.ok.tables_dir
    written = store.write_trial_trace(tmp_path, trace)
    assert written.is_ok()
    assert written.ok.stat().st_mode & 0o777 == 0o600
    assert store.write_trial_trace(tmp_path, trace).is_ok()
    foreign = tmp_path / "outside"
    foreign.mkdir()
    (tmp_path / "trials" / "summary").symlink_to(foreign, target_is_directory=True)
    assert store.write_trial_trace(tmp_path, _summary()).is_error()
    assert list(foreign.iterdir()) == []


def test_sqlite_fallback_enforces_holdout(tmp_path: Path) -> None:
    store = DuckDbTraceStore(sqlite_fallback=True)
    res = store.compact_campaign(
        tmp_path, (_full_trace("hidden", "test"), _full_trace("train", "train"))
    )
    assert res.is_ok()
    (res.ok.tables_dir / "public.duckdb").unlink()
    sql = "SELECT trial_id FROM hook_events"
    visible = store.query_readonly_sql(tmp_path, sql)
    assert visible.is_ok()
    assert visible.ok.backend == "sqlite_fallback"
    assert visible.ok.rows == (("train",),)


@pytest.mark.property
@given(
    st.sampled_from(["SELECT", "WITH"]),
    st.sampled_from(["DROP", "ATTACH", "COPY", "PRAGMA", "LOAD", "ALTER"]),
    st.text(alphabet=" \t\n", max_size=8),
)
def test_sql_never_accepts_stacked_statements(prefix: str, action: str, space: str) -> None:
    assert validate_readonly_sql(f"{prefix} 1;{space}{action}").is_error()
