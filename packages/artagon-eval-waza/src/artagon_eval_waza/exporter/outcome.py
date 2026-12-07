"""Waza `schemaVersion: "1.0"` EvaluationOutcome export from redacted trial trace summaries."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Final, Literal

from expression import Error, Ok, Option, Some
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import (
    ArmId,
    HmacKeyId,
    RedactedStr,
    TaskId,
    static_redacted_literal,
)
from artagon_eval_core.domain.types import JsonValue
from artagon_eval_core.plugins.contracts import (
    AdapterRuntimeDeps,
    TelemetryExportReceipt,
    TelemetryExportRequest,
)
from artagon_eval_core.ports.effects import TrialTraceSummary
from artagon_eval_core.runtime.jcs import jcs_bytes
from artagon_eval_waza._errors import schema_error, tamper_error
from artagon_eval_waza._fp import collect
from artagon_eval_waza._jsonio import JsonObject

__all__ = [
    "WAZA_OUTCOME_SCHEMA_VERSION",
    "WazaRunStatus",
    "build_outcome_documents",
    "export_waza_outcome",
    "trial_waza_status",
]

WAZA_OUTCOME_SCHEMA_VERSION: Final[str] = "1.0"
WazaRunStatus = Literal["passed", "failed", "error"]
_ERROR_STATUSES: Final[frozenset[str]] = frozenset(
    {"timeout", "quota_censored", "billing_violation", "isolation_failed", "multiplexer_failed"}
)
_DEFAULT_TIMEOUT_SEC: Final[int] = 300
type ArmDocs = tuple[tuple[ArmId, JsonObject], ...]
type TextHasher = Callable[[str], EvalResult[str]]


def trial_waza_status(trace: TrialTraceSummary) -> WazaRunStatus:
    if trace.status in _ERROR_STATUSES:
        return "error"
    return "passed" if trace.status == "completed" else "failed"


def _task_status(statuses: tuple[WazaRunStatus, ...]) -> WazaRunStatus:
    if statuses and all(status == "passed" for status in statuses):
        return "passed"
    if "error" in statuses and "passed" not in statuses:
        return "error"
    return "failed"


def _obj(pairs: Mapping[str, JsonValue]) -> JsonObject:
    return HashTrieMap(pairs)


def _run_doc(number: int, trace: TrialTraceSummary, final_output: str) -> JsonObject:
    digest = _obj(
        {"total_turns": 1, "tool_call_count": 0, "tokens_in": 0, "tokens_out": 0, "tokens_total": 0}
    )
    return _obj(
        {
            "run_number": number,
            "attempts": 1,
            "status": trial_waza_status(trace),
            "duration_ms": round(trace.duration_ms),
            "validations": _obj({}),
            "session_digest": digest,
            "final_output": final_output,
        }
    )


def _task_doc(
    task_id: TaskId, runs: tuple[TrialTraceSummary, ...], hasher: TextHasher
) -> EvalResult[JsonObject]:
    def text(trace: TrialTraceSummary) -> EvalResult[str]:
        return hasher(str(trace.final_output_text.default_value(static_redacted_literal(""))))

    def build(outputs: tuple[str, ...]) -> JsonObject:
        docs = tuple(
            _run_doc(idx, trace, out)
            for idx, (trace, out) in enumerate(zip(runs, outputs, strict=True), start=1)
        )
        status = _task_status(tuple(trial_waza_status(trace) for trace in runs))
        return _obj({"test_id": task_id, "display_name": task_id, "status": status, "runs": docs})

    return collect(runs, text).map(build)


def _summary(tasks: tuple[JsonObject, ...], runs: tuple[TrialTraceSummary, ...]) -> JsonObject:
    statuses = tuple(task.get("status") for task in tasks)
    total = len(tasks)
    passed = statuses.count("passed")
    rate = passed / total if total else 0.0
    return _obj(
        {
            "total_tests": total,
            "succeeded": passed,
            "failed": statuses.count("failed"),
            "errors": statuses.count("error"),
            "skipped": 0,
            "pass_rate": rate,
            "aggregate_score": rate,
            "duration_ms": sum(round(trace.duration_ms) for trace in runs),
        }
    )


def _arm_doc(
    request: TelemetryExportRequest,
    arm_id: ArmId,
    buckets: Mapping[TaskId, list[TrialTraceSummary]],
    *,
    timestamp: str,
    hasher: TextHasher,
) -> EvalResult[JsonObject]:
    grouped = tuple(
        (task_id, tuple(sorted(runs, key=lambda trace: trace.trial_id)))
        for task_id, runs in sorted(buckets.items())
    )
    traces = tuple(trace for _, runs in grouped for trace in runs)
    runs_per_test = max((len(runs) for _, runs in grouped), default=1)

    def build(tasks: tuple[JsonObject, ...]) -> JsonObject:
        summary = _summary(tasks, traces)
        name = f"{request.campaign_id}-{arm_id}"
        config = _obj(
            {
                "runs_per_test": runs_per_test,
                "model_id": "unknown",
                "engine_type": "harness-eval",
                "timeout_sec": _DEFAULT_TIMEOUT_SEC,
            }
        )
        completion = summary.get("pass_rate")
        metric = _obj(
            {
                "name": "task_completion",
                "score": completion,
                "passed": (isinstance(completion, float) and completion >= 0.75),
            }
        )
        meta = _obj(
            {
                "campaign_id": request.campaign_id,
                "arm_id": arm_id,
                "holdout_payloads_hashed": request.hash_holdout_payloads,
            }
        )
        return _obj(
            {
                "schemaVersion": WAZA_OUTCOME_SCHEMA_VERSION,
                "eval_id": name,
                "skill": request.campaign_id,
                "eval_name": name,
                "timestamp": timestamp,
                "config": config,
                "summary": summary,
                "metrics": _obj({"task_completion": metric}),
                "tasks": tasks,
                "metadata": meta,
            }
        )

    return collect(grouped, lambda item: _task_doc(item[0], item[1], hasher)).map(build)


def _hasher(request: TelemetryExportRequest, deps: AdapterRuntimeDeps) -> EvalResult[TextHasher]:
    def scrub_only(text: str) -> EvalResult[str]:
        return Ok(str(deps.scrubber.scrub(text)))

    def hmac_text(key: HmacKeyId) -> TextHasher:
        def run(text: str) -> EvalResult[str]:
            scrubbed = str(deps.scrubber.scrub(text))
            return deps.custody.sign_canonical_payload(key, scrubbed.encode("utf-8")).map(
                lambda tag: f"hmac-sha256:{tag}"
            )

        return run

    if not request.hash_holdout_payloads:
        return Ok(scrub_only)
    match request.hmac_key_id:
        case Some(key):
            return Ok(hmac_text(key))
        case _:
            return Error(tamper_error("holdout_split_contaminated"))


def build_outcome_documents(
    request: TelemetryExportRequest, deps: AdapterRuntimeDeps
) -> EvalResult[ArmDocs]:
    """Build one deterministic Waza outcome document per arm (sorted arms, tasks, trials)."""
    traces = request.traces
    if not traces:
        return Error(schema_error("empty_campaign_traces"))
    if any(trace.campaign_id != request.campaign_id for trace in traces):
        return Error(tamper_error("trace_campaign_mismatch"))
    timestamp = deps.clock.utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")
    buckets: dict[ArmId, dict[TaskId, list[TrialTraceSummary]]] = {}
    for trace in traces:
        buckets.setdefault(trace.arm_id, {}).setdefault(trace.task_id, []).append(trace)
    arms = tuple(sorted(buckets))

    def per_arm(hasher: TextHasher, arm_id: ArmId) -> EvalResult[tuple[ArmId, JsonObject]]:
        doc = _arm_doc(request, arm_id, buckets[arm_id], timestamp=timestamp, hasher=hasher)
        return doc.map(lambda body: (arm_id, body))

    return _hasher(request, deps).bind(
        lambda hasher: collect(arms, lambda arm: per_arm(hasher, arm))
    )


def _write_json(
    deps: AdapterRuntimeDeps, out_dir: Path, name: str, doc: JsonObject
) -> EvalResult[None]:
    return jcs_bytes(doc).bind(
        lambda payload: deps.fs.resolve_contained(out_dir, name).bind(
            lambda path: deps.fs.atomic_write_0600(path, payload + b"\n")
        )
    )


def _write_all(
    deps: AdapterRuntimeDeps, out_dir: Path, request: TelemetryExportRequest, docs: ArmDocs
) -> EvalResult[RedactedStr]:
    files = _obj({arm: f"{arm}.waza-outcome.json" for arm, _ in docs})
    index = _obj(
        {
            "schema_version": "waza-outcome-index/v1",
            "campaign_id": request.campaign_id,
            "arms": files,
        }
    )
    written = collect(
        docs, lambda item: _write_json(deps, out_dir, f"{item[0]}.waza-outcome.json", item[1])
    )
    return written.bind(lambda _done: _write_json(deps, out_dir, "index.json", index)).map(
        lambda _none: deps.scrubber.scrub(str(out_dir))
    )


def export_waza_outcome(
    request: TelemetryExportRequest, deps: AdapterRuntimeDeps
) -> EvalResult[TelemetryExportReceipt]:
    """Export traces as Waza outcome JSON; write 0600 files atomically only into `out_path`."""
    out_dir: Option[Path] = request.out_path.map(lambda confined: confined.path)

    def destination(docs: ArmDocs) -> EvalResult[RedactedStr]:
        match out_dir:
            case Some(path):
                return _write_all(deps, path, request, docs)
            case _:
                return Ok(static_redacted_literal("in-memory waza-outcome documents"))

    return build_outcome_documents(request, deps).bind(
        lambda docs: destination(docs).map(
            lambda dest: TelemetryExportReceipt(
                sink_name="waza-outcome",
                exported_trial_count=len(request.traces),
                holdout_payloads_hashed=request.hash_holdout_payloads,
                destination=dest,
            )
        )
    )
