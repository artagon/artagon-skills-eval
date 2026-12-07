"""Read-only querying of full or physically separated train/validation catalogs."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from expression import Error, Ok

from artagon_eval_core.domain.errors import EvalResult, SchemaUsageError
from artagon_eval_core.domain.primitives import (
    NonEmptyStr,
    RedactedJsonValue,
    static_redacted_literal,
)
from artagon_eval_core.domain.trace_models import FourLayerTrialTrace
from artagon_eval_core.ports.effects import CompactionReceipt, SecretScrubberPort, SqlQueryResult
from artagon_eval_core.runtime.redact import SecretVault
from artagon_eval_core.store.drivers import open_duckdb
from artagon_eval_core.store.parquet_writer import compact_campaign
from artagon_eval_core.store.rows import Trace, clean_json, flatten
from artagon_eval_core.store.sql_guard import validate_readonly_sql
from artagon_eval_core.store.trace_file import write_json


def _cell(value: object, scrubber: SecretScrubberPort) -> RedactedJsonValue:
    if value is None or isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        return scrubber.scrub(value)
    msg = "Unsupported query result type"
    raise ValueError(msg)


def _result(
    backend: Literal["duckdb", "sqlite_fallback"],
    names: Sequence[Sequence[object]],
    rows: Sequence[Sequence[object]],
    scrubber: SecretScrubberPort,
) -> SqlQueryResult:
    return SqlQueryResult(
        backend=backend,
        columns=tuple(scrubber.scrub(str(col[0])) for col in names),
        rows=tuple(tuple(_cell(v, scrubber) for v in row) for row in rows),
    )


def _catalog(root: Path, allow_holdout: bool) -> Path:
    base = (root / "tables").resolve(strict=True)
    if base.parent != root.resolve():
        msg = "Invalid campaign generation"
        raise ValueError(msg)
    return base / ("traces" if allow_holdout is True else "public")


def _read_sqlite(path: Path, sql: str, scrubber: SecretScrubberPort) -> SqlQueryResult:
    if path.is_symlink():
        msg = "Invalid database link"
        raise ValueError(msg)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        _ = db.execute("PRAGMA trusted_schema=OFF")
        _ = db.execute("PRAGMA query_only=ON")
        cursor = db.execute(sql)
        return _result("sqlite_fallback", cursor.description, cursor.fetchall(), scrubber)


def _query(
    root: Path, sql: str, allow_holdout: bool, scrubber: SecretScrubberPort
) -> EvalResult[SqlQueryResult]:
    try:
        catalog = _catalog(root, allow_holdout)
        path = catalog.with_suffix(".duckdb")
        if path.is_file() and not path.is_symlink():
            try:
                with open_duckdb(path, readonly=True) as conn:
                    data = conn.execute(sql)
                    return Ok(_result("duckdb", data.description, data.fetchall(), scrubber))
            except ModuleNotFoundError:
                return Ok(_read_sqlite(catalog.with_suffix(".sqlite"), sql, scrubber))
        return Ok(_read_sqlite(catalog.with_suffix(".sqlite"), sql, scrubber))
    except (OSError, ValueError, TypeError, sqlite3.Error, ImportError):
        return Error(
            SchemaUsageError(
                reason_code="trace_query_failed",
                message=static_redacted_literal("Read-only trace query failed"),
            )
        )


def query_campaign_sql(
    campaign_dir: Path,
    sql: str,
    *,
    allow_holdout: bool = False,
    scrubber: SecretScrubberPort | None = None,
) -> EvalResult[SqlQueryResult]:
    return validate_readonly_sql(sql).bind(
        lambda s: _query(campaign_dir, s, allow_holdout, scrubber or SecretVault())
    )


@dataclass(frozen=True, slots=True)
class DuckDbTraceStore:
    sqlite_fallback: bool = False
    scrubber: SecretScrubberPort = field(default_factory=SecretVault)

    def compact_campaign(
        self, campaign_dir: Path, traces: tuple[Trace, ...]
    ) -> EvalResult[CompactionReceipt]:
        return compact_campaign(
            campaign_dir, traces, sqlite_fallback=self.sqlite_fallback, scrubber=self.scrubber
        )

    def query_readonly_sql(
        self, campaign_dir: Path, sql: NonEmptyStr, *, allow_holdout: bool = False
    ) -> EvalResult[SqlQueryResult]:
        return query_campaign_sql(
            campaign_dir, sql, allow_holdout=allow_holdout, scrubber=self.scrubber
        )

    def write_trial_trace(self, campaign_dir: Path, trace: Trace) -> EvalResult[Path]:
        try:
            _ = flatten((trace,), self.scrubber)
            trial_id = (
                trace.trial.trial_id if isinstance(trace, FourLayerTrialTrace) else trace.trial_id
            )
            return Ok(
                write_json(
                    campaign_dir, self.scrubber.scrub(trial_id), clean_json(trace, self.scrubber)
                )
            )
        except (OSError, ValueError, TypeError):
            return Error(
                SchemaUsageError(
                    reason_code="trace_write_failed",
                    message=static_redacted_literal("Trace write failed"),
                )
            )
