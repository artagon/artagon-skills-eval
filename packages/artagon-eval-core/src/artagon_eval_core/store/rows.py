"""Normalize and scrub trace records before either store backend receives them."""

from __future__ import annotations

from typing import Final

from pydantic import TypeAdapter
from rpds import HashTrieMap

from artagon_eval_core.domain.trace_models import (
    TRACE_TABLE_NAMES,
    FileDiffRecord,
    FourLayerTrialTrace,
    TraceTableName,
)
from artagon_eval_core.domain.types import FrozenModel, JsonScalar, JsonValue
from artagon_eval_core.ports.effects import SecretScrubberPort, TrialTraceSummary
from artagon_eval_core.store.schema_tables import NESTED

type Trace = FourLayerTrialTrace | TrialTraceSummary
type TableRows = dict[TraceTableName, list[dict[str, JsonScalar]]]
_JSON: Final[TypeAdapter[JsonValue]] = TypeAdapter(JsonValue)


def clean_record(record: FrozenModel, scrubber: SecretScrubberPort) -> HashTrieMap[str, JsonValue]:
    raw = _JSON.validate_json(record.model_dump_json(warnings="error"))
    if not isinstance(raw, HashTrieMap):
        msg = "Invalid trace row"
        raise TypeError(msg)
    if not isinstance(record, FileDiffRecord) and raw.get("redaction_applied") is not True:
        msg = "Unredacted trace row"
        raise ValueError(msg)
    clean = scrubber.scrub_json(raw)
    if not isinstance(clean, HashTrieMap):
        msg = "Invalid scrubbed record"
        raise TypeError(msg)
    return HashTrieMap((key, _JSON.validate_python(val)) for key, val in clean.items())


def clean_json(record: FrozenModel, scrubber: SecretScrubberPort) -> bytes:
    return _JSON.dump_json(clean_record(record, scrubber))


def _scalar(value: JsonValue) -> JsonScalar:
    if value is None or isinstance(value, (int, float, str)):
        return value
    msg = "Unexpected structured column"
    raise ValueError(msg)


def _row(record: FrozenModel, scrubber: SecretScrubberPort) -> dict[str, JsonScalar]:
    data = clean_record(record, scrubber)
    row = {k: _scalar(v) for k, v in data.items() if k not in NESTED}
    row.update({k + "_json": _JSON.dump_json(v).decode() for k, v in data.items() if k in NESTED})
    row["redaction_applied"] = True
    return row


def require_redacted(flag: object) -> None:
    if flag is not True:
        msg = "Missing redaction marker"
        raise ValueError(msg)


def _child(
    record: FrozenModel, parent: dict[str, JsonScalar], scrubber: SecretScrubberPort
) -> dict[str, JsonScalar]:
    row = _row(record, scrubber)
    if any(
        row[key] != parent[key]
        for key in ("trial_id", "campaign_id", "arm_id", "task_id", "harness")
        if key in row
    ):
        msg = "Trace row ownership mismatch"
        raise ValueError(msg)
    return row


def flatten(traces: tuple[Trace, ...], scrubber: SecretScrubberPort) -> TableRows:
    tables: TableRows = {t: [] for t in TRACE_TABLE_NAMES}
    for trace in traces:
        require_redacted(trace.redaction_applied)
        if isinstance(trace, FourLayerTrialTrace):
            row = _row(trace.trial, scrubber)
            children = (
                trace.spans,
                trace.tool_calls,
                trace.mcp_calls,
                trace.file_diffs,
                trace.hook_events,
            )
            for table, records in zip(TRACE_TABLE_NAMES[1:], children, strict=True):
                tables[table].extend(_child(record, row, scrubber) for record in records)
            row["final_output_text"] = trace.final_output_text.map(scrubber.scrub).default_value(
                None
            )
        else:
            row = _row(trace, scrubber)
        tables["trials"].append(row)
    if len({row["trial_id"] for row in tables["trials"]}) != len(traces):
        msg = "Duplicate trial identifier"
        raise ValueError(msg)
    return tables
