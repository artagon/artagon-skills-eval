"""Lazy Phoenix dataset client with an explicit, policy-bound HTTP transport."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import closing
from importlib import import_module
from importlib.util import find_spec
from typing import Protocol, runtime_checkable
from urllib.parse import urlsplit

from expression import Error, Ok
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import (
    AdapterUnavailableError,
    EvalResult,
    IsolationTamperError,
    SchemaUsageError,
)
from artagon_eval_core.domain.primitives import (
    ConfinedScratchPath,
    HmacKeyId,
    RedactedJsonValue,
    static_redacted_literal,
)
from artagon_eval_core.plugins.contracts import AdapterRuntimeDeps, ExportEndpointPolicy
from artagon_eval_core.runtime.curation import CuratedRecord, CurationBatch
from artagon_eval_core.store.drivers import symbol
from artagon_eval_observability._curation import (
    CuratedDatasetReceipt,
    DatasetUpload,
    export_curated_dataset as _curate,
)
from artagon_eval_observability._export import validated_endpoint


@runtime_checkable
class _HttpClient(Protocol):
    def close(self) -> None: ...


class _Datasets(Protocol):
    def create_dataset(self, *, name: str, examples: tuple[dict[str, object], ...]) -> object: ...


@runtime_checkable
class _PhoenixClient(Protocol):
    @property
    def datasets(self) -> _Datasets: ...


def _http_error(get_attribute: Callable[[object, str], object] = getattr) -> type[Exception]:
    candidate = get_attribute(import_module("httpx"), "HTTPError")
    if not isinstance(candidate, type) or not issubclass(candidate, Exception):
        raise TypeError
    return candidate


def sdk_unavailable() -> AdapterUnavailableError:
    return AdapterUnavailableError(
        reason_code="phoenix_sdk_unavailable",
        message=static_redacted_literal("Phoenix SDK is unavailable"),
        adapter_name="phoenix",
        install_extra="phoenix",
    )


def require_sdk_namespace() -> None:
    # The client and OTel wheels share an implicit namespace package.
    spec = find_spec("phoenix")
    if spec is None or spec.origin is not None or spec.submodule_search_locations is None:
        raise ImportError


def _wire(value: RedactedJsonValue) -> object:
    if isinstance(value, HashTrieMap):
        return {key: _wire(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return tuple(_wire(item) for item in value)
    return value


def _example(row: RedactedJsonValue) -> dict[str, object]:
    if not isinstance(row, HashTrieMap):
        raise TypeError
    inputs = {key: _wire(item) for key, item in row.items() if key != "expected_output"}
    outputs = {"expected_output": _wire(row.get("expected_output"))}
    return {"input": inputs, "output": outputs}


def _publish(target: str, name: str, batch: CurationBatch) -> EvalResult[None]:
    try:
        require_sdk_namespace()
        http_error = _http_error()
        http_client = symbol("httpx", "Client")
        phoenix_client = symbol("phoenix.client", "Client")
    except (ImportError, AttributeError, TypeError, ValueError):
        return Error(sdk_unavailable())
    try:
        client = http_client(base_url=target, trust_env=False, follow_redirects=False, timeout=10)
        if not isinstance(client, _HttpClient):
            return Error(sdk_unavailable())
        with closing(client):
            phoenix = phoenix_client(http_client=client)
            if not isinstance(phoenix, _PhoenixClient):
                return Error(sdk_unavailable())
            _ = phoenix.datasets.create_dataset(
                name=name, examples=tuple(_example(row) for row in batch.rows)
            )
    except (http_error, OSError, ValueError, TypeError, AttributeError):
        return Error(
            IsolationTamperError(
                reason_code="phoenix_dataset_export_failed",
                message=static_redacted_literal("Phoenix dataset upload failed"),
            )
        )
    return Ok(None)


def export_curated_dataset(
    records: tuple[CuratedRecord, ...],
    deps: AdapterRuntimeDeps,
    *,
    key_id: HmacKeyId,
    out_path: ConfinedScratchPath | None = None,
    upload: DatasetUpload | None = None,
    endpoint: ExportEndpointPolicy | None = None,
    dataset_name: str = "skill-eval-curated",
) -> EvalResult[CuratedDatasetReceipt]:
    """Export a verified batch to scratch, an injected upload, or a Phoenix base URL."""
    if endpoint is None:
        return _curate(records, deps, key_id=key_id, out_path=out_path, upload=upload)
    if out_path is not None or upload is not None or not dataset_name.strip():
        return Error(
            SchemaUsageError(
                reason_code="invalid_phoenix_dataset_destination",
                message=static_redacted_literal("Select one Phoenix dataset destination and name"),
            )
        )
    return validated_endpoint(endpoint).bind(
        lambda target: _upload_to_endpoint(target, dataset_name, records, deps, key_id)
    )


def _upload_to_endpoint(
    target: str,
    name: str,
    records: tuple[CuratedRecord, ...],
    deps: AdapterRuntimeDeps,
    key_id: HmacKeyId,
) -> EvalResult[CuratedDatasetReceipt]:
    if urlsplit(target).query:
        return Error(
            SchemaUsageError(
                reason_code="invalid_phoenix_dataset_endpoint",
                message=static_redacted_literal(
                    "Phoenix dataset base URL forbids query parameters"
                ),
            )
        )
    return _curate(
        records,
        deps,
        key_id=key_id,
        upload=lambda batch: _publish(target, deps.scrubber.scrub(name), batch).map(
            lambda _: deps.scrubber.scrub(target)
        ),
    )
