"""Export complete, pre-redacted four-layer traces to OTLP."""

from __future__ import annotations

from expression import Error, Ok
from google.protobuf.json_format import ParseError

from artagon_eval_core.domain.errors import EvalResult, IsolationTamperError, SchemaUsageError
from artagon_eval_core.domain.primitives import HmacKeyId, static_redacted_literal
from artagon_eval_core.domain.trace_models import FourLayerTrialTrace
from artagon_eval_core.ports.effects import HmacCustodyPort, SecretScrubberPort
from artagon_eval_core.runtime.redact import SecretVault
from artagon_eval_core.store.holdout_hash import ExportRefused, ExportText, refused
from artagon_eval_core.store.otlp_proto import encode
from artagon_eval_core.store.otlp_spans import WireMap, spans_for
from artagon_eval_core.store.otlp_transport import send_otlp


def _check_restricted_export(
    restricted: bool,
    *,
    hash_holdout_payloads: bool,
    custody: HmacCustodyPort | None,
    key_id: HmacKeyId | None,
) -> IsolationTamperError | None:
    if not restricted:
        return None
    if hash_holdout_payloads is not True:
        return IsolationTamperError(
            reason_code="holdout_split_contaminated",
            message=static_redacted_literal("Holdout or unknown split requires payload hashing"),
        )
    if custody is None or key_id is None:
        return refused()
    return None


def encode_otlp(
    traces: tuple[FourLayerTrialTrace, ...],
    *,
    content_type: str = "application/json",
    hash_holdout_payloads: bool = False,
    custody: HmacCustodyPort | None = None,
    key_id: HmacKeyId | None = None,
    scrubber: SecretScrubberPort | None = None,
) -> EvalResult[bytes]:
    resources: list[list[WireMap]] = []
    vault = scrubber or SecretVault()
    if (custody is None) != (key_id is None):
        return Error(refused())
    try:
        for trace in traces:
            restricted = trace.trial.split.default_value(None) not in ("train", "val")
            rejection = _check_restricted_export(
                restricted,
                hash_holdout_payloads=hash_holdout_payloads,
                custody=custody,
                key_id=key_id,
            )
            if rejection is not None:
                return Error(rejection)
            resources.append(spans_for(trace, ExportText(vault, restricted, custody, key_id)))
        return Ok(encode(resources, content_type))
    except ExportRefused as exc:
        return Error(exc.error)
    except (ValueError, TypeError, ImportError, OverflowError, ParseError):
        return Error(
            SchemaUsageError(
                reason_code="invalid_otlp_trace",
                message=static_redacted_literal("Cannot encode OTLP trace"),
            )
        )


def export_otlp(
    traces: tuple[FourLayerTrialTrace, ...],
    endpoint: str,
    *,
    content_type: str = "application/json",
    hash_holdout_payloads: bool = False,
    custody: HmacCustodyPort | None = None,
    key_id: HmacKeyId | None = None,
    allow_remote_export: bool = False,
    bearer_token: str | None = None,
    scrubber: SecretScrubberPort | None = None,
) -> EvalResult[None]:
    return encode_otlp(
        traces,
        content_type=content_type,
        hash_holdout_payloads=hash_holdout_payloads,
        custody=custody,
        key_id=key_id,
        scrubber=scrubber,
    ).bind(
        lambda body: send_otlp(
            endpoint,
            body,
            content_type,
            allow_remote_export=allow_remote_export,
            bearer_token=bearer_token,
        )
    )
