"""Production `TraceService` wiring DuckDB read-only SQL, OTLP export, and plugin sinks."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Final, Literal

from expression import NOTHING, Error, Some

from artagon_eval_core.cli.overlays import write_private
from artagon_eval_core.cli.services import TraceExportOptions, invalid
from artagon_eval_core.cli.wiring_io import load_campaign_traces, load_hmac_custody
from artagon_eval_core.domain.errors import EvalResult, IsolationTamperError
from artagon_eval_core.domain.primitives import CampaignId, static_redacted_literal
from artagon_eval_core.domain.trace_models import FourLayerTrialTrace
from artagon_eval_core.plugins.contracts import (
    AdapterRuntimeDeps,
    ExportEndpointPolicy,
    TelemetryExportReceipt,
    TelemetryExportRequest,
)
from artagon_eval_core.plugins.registry import PluginRegistry
from artagon_eval_core.ports import effects as fx
from artagon_eval_core.shell.custody_fs import tamper
from artagon_eval_core.shell.custody_hmac import PosixHmacCustodyPort, default_custody_dir
from artagon_eval_core.store.duckdb_query import query_campaign_sql
from artagon_eval_core.store.otlp_export import encode_otlp, export_otlp

__all__ = ["LiveTraceService", "TraceDeps"]

type _SinkLiteral = Literal["phoenix", "mlflow", "langfuse-otlp", "otlp-json", "waza-outcome"]
_SINK_LITERALS: Final[Mapping[str, _SinkLiteral]] = MappingProxyType(
    {
        "phoenix": "phoenix",
        "mlflow": "mlflow",
        "langfuse-otlp": "langfuse-otlp",
        "otlp-json": "otlp-json",
        "waza-outcome": "waza-outcome",
    }
)


@dataclass(frozen=True, slots=True)
class TraceDeps:
    scrubber: fx.SecretScrubberPort
    registry: PluginRegistry
    fs: fx.FilesystemPort
    runner: fx.SubprocessPort
    keyring: fx.KeyringPort | None
    clock: fx.ClockPort
    env: Mapping[str, str]


def _trace_summary(trace: FourLayerTrialTrace) -> fx.TrialTraceSummary:
    t = trace.trial
    return fx.TrialTraceSummary(
        trial_id=t.trial_id,
        campaign_id=t.campaign_id,
        arm_id=t.arm_id,
        task_id=t.task_id,
        harness=t.harness,
        status=t.status,
        final_output_text=trace.final_output_text,
        duration_ms=t.duration_ms,
    )


def _has_holdout(traces: tuple[FourLayerTrialTrace, ...]) -> bool:
    return not traces or any(
        t.trial.split.default_value(None) not in ("train", "val") for t in traces
    )


class LiveTraceService:
    """Concrete `TraceService` backed by DuckDB read-only queries, OTLP export, and sinks."""

    def __init__(self, deps: TraceDeps) -> None:
        self._deps = deps

    def query_readonly_sql(self, campaign_dir: Path, sql: str) -> EvalResult[fx.SqlQueryResult]:
        return query_campaign_sql(
            campaign_dir, sql, allow_holdout=False, scrubber=self._deps.scrubber
        )

    def contains_holdout(self, campaign_dir: Path) -> EvalResult[bool]:
        return load_campaign_traces(campaign_dir, self._deps.scrubber).map(_has_holdout)

    def _export_otlp(
        self, options: TraceExportOptions, traces: tuple[FourLayerTrialTrace, ...]
    ) -> EvalResult[TelemetryExportReceipt]:
        ctype = (
            "application/x-protobuf"
            if options.export_format == "otlp-proto"
            else "application/json"
        )
        loaded = load_hmac_custody(self._deps.fs, options.hmac_key_file)
        if options.out is not None:
            out_path = options.out
            return loaded.bind(
                lambda pair: encode_otlp(
                    traces,
                    content_type=ctype,
                    hash_holdout_payloads=options.hash_holdout_payloads,
                    custody=pair[0],
                    key_id=pair[1],
                    scrubber=self._deps.scrubber,
                ).bind(
                    lambda body: write_private(out_path, body).map(
                        lambda _: TelemetryExportReceipt(
                            sink_name=options.export_format,
                            exported_trial_count=len(traces),
                            holdout_payloads_hashed=options.hash_holdout_payloads,
                            destination=self._deps.scrubber.scrub(str(out_path)),
                        )
                    )
                )
            )
        if options.endpoint is not None:
            endpoint = options.endpoint
            return loaded.bind(
                lambda pair: export_otlp(
                    traces,
                    endpoint,
                    content_type=ctype,
                    hash_holdout_payloads=options.hash_holdout_payloads,
                    custody=pair[0],
                    key_id=pair[1],
                    allow_remote_export=options.allow_remote_export,
                    scrubber=self._deps.scrubber,
                ).map(
                    lambda _: TelemetryExportReceipt(
                        sink_name=options.export_format,
                        exported_trial_count=len(traces),
                        holdout_payloads_hashed=options.hash_holdout_payloads,
                        destination=self._deps.scrubber.scrub(endpoint),
                    )
                )
            )
        return Error(invalid("missing_export_destination"))

    def _adapter_deps(self) -> EvalResult[AdapterRuntimeDeps]:
        d = self._deps
        if d.keyring is None:
            return Error(tamper("keyring_unavailable"))
        keyring = d.keyring
        return default_custody_dir(d.env).map(
            lambda state_dir: AdapterRuntimeDeps(
                subprocess=d.runner,
                fs=d.fs,
                keyring=keyring,
                custody=PosixHmacCustodyPort(d.fs, state_dir=state_dir),
                clock=d.clock,
                scrubber=d.scrubber,
            )
        )

    def _export_sink(
        self, options: TraceExportOptions, traces: tuple[FourLayerTrialTrace, ...]
    ) -> EvalResult[TelemetryExportReceipt]:
        sink_literal = _SINK_LITERALS.get(options.export_format)
        if sink_literal is None:
            return Error(invalid("unsupported_export_format"))
        campaign_id = traces[0].trial.campaign_id if traces else CampaignId("campaign")
        endpoint = (
            Some(
                ExportEndpointPolicy(
                    endpoint_url=options.endpoint,
                    allow_remote_export=options.allow_remote_export,
                )
            )
            if options.endpoint
            else NOTHING
        )
        request = TelemetryExportRequest(
            sink_name=sink_literal,
            campaign_id=campaign_id,
            traces=tuple(_trace_summary(trace) for trace in traces),
            endpoint=endpoint,
            hash_holdout_payloads=options.hash_holdout_payloads,
        )
        return self._deps.registry.get_sink(options.export_format).bind(
            lambda sink: self._adapter_deps().bind(lambda deps: sink.export_traces(request, deps))
        )

    def export_traces(self, options: TraceExportOptions) -> EvalResult[TelemetryExportReceipt]:
        def dispatch(traces: tuple[FourLayerTrialTrace, ...]) -> EvalResult[TelemetryExportReceipt]:
            if any(t.trial.split.default_value(None) not in ("train", "val") for t in traces) and (
                not options.hash_holdout_payloads
            ):
                return Error(
                    IsolationTamperError(
                        reason_code="holdout_hash_required",
                        message=static_redacted_literal(
                            "Holdout trace export requires --hash-holdout-payloads"
                        ),
                    )
                )
            if options.export_format in ("otlp-json", "otlp-proto", "otlp"):
                return self._export_otlp(options, traces)
            return self._export_sink(options, traces)

        return load_campaign_traces(
            options.campaign_dir, self._deps.scrubber, arm=options.arm
        ).bind(dispatch)
