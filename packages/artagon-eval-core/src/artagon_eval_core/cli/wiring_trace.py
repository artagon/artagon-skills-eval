"""Production `TraceService` wiring DuckDB read-only SQL, OTLP export, and plugin sinks."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Final, Literal
from urllib.parse import parse_qsl, urlsplit, urlunsplit

from expression import NOTHING, Error, Ok, Option, Some

from artagon_eval_core.cli.cmd_trace import holdout_hash_required
from artagon_eval_core.cli.overlays import write_private
from artagon_eval_core.cli.services import TraceExportOptions, invalid
from artagon_eval_core.cli.wiring_io import CustodyPair, load_campaign_traces, load_hmac_custody
from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import CampaignId, ConfinedScratchPath, HmacKeyId
from artagon_eval_core.domain.trace_models import FourLayerTrialTrace
from artagon_eval_core.plugins.contracts import (
    AdapterRuntimeDeps,
    ExportEndpointPolicy,
    TelemetryExportReceipt,
    TelemetryExportRequest,
    TelemetrySinkAdapter,
)
from artagon_eval_core.plugins.registry import PluginRegistry
from artagon_eval_core.ports import effects as fx
from artagon_eval_core.shell.custody_fs import tamper
from artagon_eval_core.shell.custody_hmac import PosixHmacCustodyPort, default_custody_dir
from artagon_eval_core.store.duckdb_query import query_campaign_sql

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


def _some_path(path: ConfinedScratchPath) -> Option[ConfinedScratchPath]:
    return Some(path)


def _some_endpoint(url: str, allow_remote: bool) -> Option[ExportEndpointPolicy]:
    return Some(ExportEndpointPolicy(endpoint_url=url, allow_remote_export=allow_remote))


def _is_valid_experiment_id(value: str) -> bool:
    return value.isascii() and value.isdecimal() and 1 <= len(value) <= 32


def _with_mlflow_experiment(endpoint_url: str, experiment_id: str) -> EvalResult[str]:
    if any(ch in "#\\" or not 33 <= ord(ch) <= 126 for ch in endpoint_url):
        return Ok(endpoint_url)
    url = urlsplit(endpoint_url)
    if not url.query:
        query = f"mlflow_experiment_id={experiment_id}"
        return Ok(urlunsplit((url.scheme, url.netloc, url.path, query, "")))
    try:
        params = parse_qsl(url.query, keep_blank_values=True, strict_parsing=True)
    except ValueError:
        return Error(invalid("invalid_mlflow_endpoint_query"))
    if params == [("mlflow_experiment_id", experiment_id)]:
        return Ok(endpoint_url)
    return Error(invalid("conflicting_mlflow_experiment_id"))


def _resolve_endpoint(
    sink_literal: _SinkLiteral, options: TraceExportOptions
) -> EvalResult[Option[ExportEndpointPolicy]]:
    exp_id = options.mlflow_experiment_id
    if exp_id is not None and not _is_valid_experiment_id(exp_id):
        return Error(invalid("invalid_mlflow_experiment_id"))
    raw = options.endpoint
    if raw is None:
        return Ok(NOTHING)
    if not raw.strip():
        return Error(invalid("invalid_export_endpoint"))
    resolved = (
        _with_mlflow_experiment(raw, exp_id)
        if sink_literal == "mlflow" and exp_id is not None
        else Ok(raw)
    )
    return resolved.map(lambda url: _some_endpoint(url, options.allow_remote_export))


def _confine_out_path(
    fs: fx.FilesystemPort, options: TraceExportOptions
) -> EvalResult[Option[ConfinedScratchPath]]:
    if options.out is None:
        return Ok(NOTHING)
    root = options.repo_root if options.repo_root is not None else Path.cwd()
    return fs.confine_scratch_dir(root, options.out, create=True).map(_some_path)


class LiveTraceService:
    """Concrete `TraceService` backed by DuckDB read-only queries, OTLP export, and sinks."""

    def __init__(self, deps: TraceDeps) -> None:
        self._deps = deps
        self._checked: tuple[Path, tuple[FourLayerTrialTrace, ...]] | None = None

    def query_readonly_sql(self, campaign_dir: Path, sql: str) -> EvalResult[fx.SqlQueryResult]:
        return query_campaign_sql(
            campaign_dir, sql, allow_holdout=False, scrubber=self._deps.scrubber
        )

    def _load_once(self, campaign_dir: Path) -> EvalResult[tuple[FourLayerTrialTrace, ...]]:
        """Use the traces that `contains_holdout` just checked, once; else read them."""
        checked, self._checked = self._checked, None
        if checked is not None and checked[0] == campaign_dir:
            return Ok(checked[1])
        return load_campaign_traces(campaign_dir, self._deps.scrubber, require_dir=True)

    def contains_holdout(self, campaign_dir: Path) -> EvalResult[bool]:
        """Hand the checked traces to the next export, so the proof and the export agree."""
        loaded = self._load_once(campaign_dir)
        if isinstance(loaded, Ok):
            self._checked = (campaign_dir, loaded.ok)
        return loaded.map(_has_holdout)

    def _export_otlp(
        self, options: TraceExportOptions, traces: tuple[FourLayerTrialTrace, ...]
    ) -> EvalResult[TelemetryExportReceipt]:
        # Deferred: protobuf loads only for an OTLP export, not at CLI start.
        from artagon_eval_core.store.otlp_export import encode_otlp, export_otlp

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

    def _adapter_deps(
        self, custody_override: fx.HmacCustodyPort | None = None
    ) -> EvalResult[AdapterRuntimeDeps]:
        d = self._deps
        if d.keyring is None:
            return Error(tamper("keyring_unavailable"))
        keyring = d.keyring
        custody_res: EvalResult[fx.HmacCustodyPort] = (
            Ok(custody_override)
            if custody_override is not None
            else default_custody_dir(d.env).map(
                lambda state_dir: PosixHmacCustodyPort(d.fs, state_dir=state_dir)
            )
        )
        return custody_res.map(
            lambda custody: AdapterRuntimeDeps(
                subprocess=d.runner,
                fs=d.fs,
                keyring=keyring,
                custody=custody,
                clock=d.clock,
                scrubber=d.scrubber,
            )
        )

    def _invoke_sink(
        self,
        sink: TelemetrySinkAdapter,
        sink_literal: _SinkLiteral,
        options: TraceExportOptions,
        traces: tuple[FourLayerTrialTrace, ...],
    ) -> EvalResult[TelemetryExportReceipt]:
        campaign_id = traces[0].trial.campaign_id if traces else CampaignId("campaign")
        summaries = tuple(_trace_summary(trace) for trace in traces)

        def dispatch(
            pair: CustodyPair,
            out_path: Option[ConfinedScratchPath],
            endpoint: Option[ExportEndpointPolicy],
        ) -> EvalResult[TelemetryExportReceipt]:
            key_opt: Option[HmacKeyId] = Some(pair[1]) if pair[1] is not None else NOTHING
            request = TelemetryExportRequest(
                sink_name=sink_literal,
                campaign_id=campaign_id,
                traces=summaries,
                endpoint=endpoint,
                hash_holdout_payloads=options.hash_holdout_payloads,
                hmac_key_id=key_opt,
                out_path=out_path,
            )
            return self._adapter_deps(pair[0]).bind(lambda deps: sink.export_traces(request, deps))

        return load_hmac_custody(self._deps.fs, options.hmac_key_file).bind(
            lambda pair: _confine_out_path(self._deps.fs, options).bind(
                lambda out_path: _resolve_endpoint(sink_literal, options).bind(
                    lambda endpoint: dispatch(pair, out_path, endpoint)
                )
            )
        )

    def _export_sink(
        self, options: TraceExportOptions, traces: tuple[FourLayerTrialTrace, ...]
    ) -> EvalResult[TelemetryExportReceipt]:
        sink_literal = _SINK_LITERALS.get(options.export_format)
        if sink_literal is None:
            return Error(invalid("unsupported_export_format"))
        return self._deps.registry.get_sink(options.export_format).bind(
            lambda sink: self._invoke_sink(sink, sink_literal, options, traces)
        )

    def export_traces(self, options: TraceExportOptions) -> EvalResult[TelemetryExportReceipt]:
        def dispatch(loaded: tuple[FourLayerTrialTrace, ...]) -> EvalResult[TelemetryExportReceipt]:
            # The holdout proof covers every arm of the campaign, not only the exported arm.
            if _has_holdout(loaded) and not options.hash_holdout_payloads:
                return Error(holdout_hash_required())
            arm = options.arm
            traces = tuple(t for t in loaded if arm is None or t.trial.arm_id == arm)
            if options.export_format in ("otlp-json", "otlp-proto", "otlp"):
                return self._export_otlp(options, traces)
            return self._export_sink(options, traces)

        return self._load_once(options.campaign_dir).bind(dispatch)
