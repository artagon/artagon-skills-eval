"""Pluggy entry points for Phoenix and MLflow observability."""

from __future__ import annotations

from dataclasses import dataclass
from importlib.util import find_spec

from expression import Error

from artagon_eval_core.domain.errors import EvalResult, SchemaUsageError
from artagon_eval_core.domain.primitives import static_redacted_literal
from artagon_eval_core.plugins.contracts import (
    AdapterRuntimeDeps,
    OfflineScoringReceipt,
    OfflineScoringRequest,
    TelemetryExportReceipt,
    TelemetryExportRequest,
    sink_hookimpl,
)
from artagon_eval_observability._export import invalid_sink


@dataclass(frozen=True, slots=True)
class ObservabilitySinkAdapter:
    name: str
    install_extra: str

    @sink_hookimpl
    def export_traces(
        self,
        request: TelemetryExportRequest,
        deps: AdapterRuntimeDeps,
    ) -> EvalResult[TelemetryExportReceipt]:
        if request.sink_name != self.name:
            return Error(invalid_sink())
        match self.name:
            case "phoenix":
                try:
                    spec = find_spec("phoenix")
                except (ImportError, ValueError):
                    spec = None
                if spec is not None and spec.origin is not None:
                    return Error(
                        SchemaUsageError(
                            reason_code="phoenix_namespace_conflict",
                            message=static_redacted_literal(
                                "Phoenix must remain an implicit namespace"
                            ),
                        )
                    )
                from artagon_eval_observability import phoenix_sink

                return phoenix_sink.export_traces(request, deps)
            case "mlflow":
                from artagon_eval_observability import mlflow_sink

                return mlflow_sink.export_traces(request, deps)
            case _:
                return Error(invalid_sink())

    @sink_hookimpl
    def score_offline(
        self,
        request: OfflineScoringRequest,
        deps: AdapterRuntimeDeps,
    ) -> EvalResult[OfflineScoringReceipt]:
        if request.sink_name != self.name:
            return Error(invalid_sink())
        from artagon_eval_observability import offline_scorer

        return offline_scorer.score_offline(request, deps)


def create_phoenix_sink_adapter() -> ObservabilitySinkAdapter:
    return ObservabilitySinkAdapter(name="phoenix", install_extra="phoenix")


def create_mlflow_sink_adapter() -> ObservabilitySinkAdapter:
    return ObservabilitySinkAdapter(name="mlflow", install_extra="mlflow")
