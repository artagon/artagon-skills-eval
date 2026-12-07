"""Publish a complete, immutable campaign generation with a single atomic switch."""

from __future__ import annotations

import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import mkdtemp
from uuid import uuid4

from expression import Error, Ok
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult, SchemaUsageError
from artagon_eval_core.domain.primitives import static_redacted_literal
from artagon_eval_core.domain.trace_models import TRACE_TABLE_NAMES, TraceTableName
from artagon_eval_core.domain.types import JsonScalar
from artagon_eval_core.ports.effects import CompactionReceipt, SecretScrubberPort
from artagon_eval_core.runtime.redact import SecretVault
from artagon_eval_core.store.drivers import open_duckdb, write_parquet
from artagon_eval_core.store.rows import TableRows, Trace, flatten
from artagon_eval_core.store.schema_tables import column_type, columns


def _statements(
    table: TraceTableName, rows: list[dict[str, JsonScalar]]
) -> tuple[str, str, str, list[tuple[JsonScalar, ...]]]:
    names = columns(table)
    fields = ", ".join(f'"{key}" {column_type(key)}' for key in names)
    marks = ", ".join("?" for _ in names)
    # All identifiers come from the six schema definitions. Values are bound separately.
    create = f"CREATE TABLE data_{table} ({fields})"
    insert = f"INSERT INTO data_{table} VALUES ({marks})"  # noqa: S608
    view = f"CREATE VIEW {table} AS SELECT * FROM data_{table}"  # noqa: S608
    return create, insert, view, [tuple(row.get(k) for k in names) for row in rows]


def _database(path: Path, tables: TableRows, *, sqlite: bool) -> None:
    with closing(sqlite3.connect(path)) if sqlite else open_duckdb(path, readonly=False) as conn:
        for table in TRACE_TABLE_NAMES:
            create, insert, view, values = _statements(table, tables[table])
            _ = conn.execute(create)
            if values:
                _ = conn.executemany(insert, values)
            _ = conn.execute(view)
        if isinstance(conn, sqlite3.Connection):
            conn.commit()


def _visible_rows(tables: TableRows) -> TableRows:
    visible = {r["trial_id"] for r in tables["trials"] if r.get("split") in ("train", "val")}
    return {t: [r for r in rows if r["trial_id"] in visible] for t, rows in tables.items()}


def _write_native(stage: Path, tables: TableRows, public: TableRows) -> None:
    for table in TRACE_TABLE_NAMES:
        schema = tuple((k, column_type(k)) for k in columns(table))
        write_parquet(stage / f"{table}.parquet", schema, tables[table])
    _database(stage / "traces.duckdb", tables, sqlite=False)
    _database(stage / "public.duckdb", public, sqlite=False)


def _publish_generation(stage: Path, tables: TableRows, sqlite_fallback: bool) -> CompactionReceipt:
    public = _visible_rows(tables)
    # Keep restricted SQL physically isolated from holdout rows, even in subqueries.
    duck = True
    try:
        _write_native(stage, tables, public)
    except ModuleNotFoundError:
        if not sqlite_fallback:
            raise
        duck = False
        for artifact in stage.iterdir():
            artifact.unlink()
    if sqlite_fallback:
        _database(stage / "traces.sqlite", tables, sqlite=True)
        _database(stage / "public.sqlite", public, sqlite=True)
    return CompactionReceipt(
        tables_dir=stage,
        row_counts=HashTrieMap({str(t): len(v) for t, v in tables.items()}),
        parquet_written=duck,
        duckdb_written=duck,
        sqlite_fallback_written=sqlite_fallback,
    )


def _compact(campaign_dir: Path, tables: TableRows, sqlite_fallback: bool) -> CompactionReceipt:
    campaign_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    stage = Path(mkdtemp(dir=campaign_dir, prefix=".tables-"))
    link = campaign_dir / (".publish-" + uuid4().hex)
    published = False
    try:
        receipt = _publish_generation(stage, tables, sqlite_fallback)
        link.symlink_to(stage.name, target_is_directory=True)
        _ = link.replace(campaign_dir / "tables")
        published = True
        return receipt
    finally:
        link.unlink(missing_ok=True)
        if not published:
            shutil.rmtree(stage)


def compact_campaign(
    campaign_dir: Path,
    traces: tuple[Trace, ...],
    *,
    sqlite_fallback: bool = False,
    scrubber: SecretScrubberPort | None = None,
) -> EvalResult[CompactionReceipt]:
    try:
        return Ok(
            _compact(campaign_dir, flatten(traces, scrubber or SecretVault()), sqlite_fallback)
        )
    except (OSError, sqlite3.Error, ValueError, TypeError, ImportError, OverflowError):
        return Error(
            SchemaUsageError(
                reason_code="trace_compaction_failed",
                message=static_redacted_literal("Trace compaction failed"),
            )
        )
