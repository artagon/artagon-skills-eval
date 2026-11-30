# Bounded Prometheus Metrics & OpenTelemetry

## Table of Contents

- [1. Factory-Injected `CollectorRegistry` & Cardinality-Bounded Golden Signals](#1-factory-injected-collectorregistry--cardinality-bounded-golden-signals)
- [2. Explicit OpenTelemetry `TracerProvider` & Log-Trace Correlation](#2-explicit-opentelemetry-tracerprovider--log-trace-correlation)
- [3. Canonical W3C `traceparent` + `X-Correlation-ID` Outbound `httpx` Helper](#3-canonical-w3c-traceparent--x-correlation-id-outbound-httpx-helper)
- [4. Offline Span Assertions (`InMemorySpanExporter`) & Production Antipattern](#4-offline-span-assertions-inmemoryspanexporter--production-antipattern)

## 1. Factory-Injected `CollectorRegistry` & Cardinality-Bounded Golden Signals

Never instantiate `Counter(...)` or `Histogram(...)` at module import time against Prometheus's default global `REGISTRY`: re-importing or creating isolated test apps raises `ValueError: Duplicated timeseries in CollectorRegistry`. Inject an explicit `CollectorRegistry` into `make_http_metrics(registry)` inside `bootstrap.py` (for multi-worker pre-fork servers such as Gunicorn, configure `PROMETHEUS_MULTIPROC_DIR` and `multiprocess.MultiProcessCollector(registry)` at startup).

Bound every label's domain strictly:
- **Method:** Normalize via `normalize_http_method` (`GET`, `POST`, `PUT`, `PATCH`, `DELETE`, `HEAD`, `OPTIONS`, or `"OTHER"`).
- **Route:** Extract parameterized route templates (`"/v1/orders/{order_id}"`) via `extract_route_template(scope)` (`"__unmatched__"` on `404`), never raw `request.url.path`, `user_id`, `tenant_id`, or `email`.
- **Exception safety:** Initialize `status_code = "500"` **before** entering `try:` so unhandled exceptions never trigger `UnboundLocalError` inside `finally:`.

```python recipe tier=2 requires=3.12
from __future__ import annotations

import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Final

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

ALLOWED_HTTP_METHODS: Final[frozenset[str]] = frozenset(
    {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
)
LATENCY_BUCKETS_SECONDS: Final[tuple[float, ...]] = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
)


def normalize_http_method(raw_method: str) -> str:
    upper = raw_method.upper()
    return upper if upper in ALLOWED_HTTP_METHODS else "OTHER"


def extract_route_template(scope: Mapping[str, object]) -> str:
    route = scope.get("route")
    template: object = getattr(route, "path", None)
    return template if isinstance(template, str) and template else "__unmatched__"


@dataclass(frozen=True, slots=True, kw_only=True)
class HttpMetrics:
    requests_total: Counter
    request_duration_seconds: Histogram
    in_flight_requests: Gauge


def make_http_metrics(registry: CollectorRegistry) -> HttpMetrics:
    return HttpMetrics(
        requests_total=Counter(
            "http_server_requests_total",
            "Total HTTP requests by bounded method, route template, and status.",
            labelnames=("method", "route", "status_code"),
            registry=registry,
        ),
        request_duration_seconds=Histogram(
            "http_server_request_duration_seconds",
            "HTTP server latency distribution in seconds.",
            labelnames=("method", "route"),
            buckets=LATENCY_BUCKETS_SECONDS,
            registry=registry,
        ),
        in_flight_requests=Gauge(
            "http_server_in_flight_requests",
            "Concurrent in-flight HTTP requests.",
            labelnames=("method",),
            registry=registry,
        ),
    )


async def observe_http_call(
    metrics: HttpMetrics,
    scope: Mapping[str, object],
    raw_method: str,
    call_next: Callable[[], Awaitable[int]],
) -> int:
    method = normalize_http_method(raw_method)
    status_code = "500"
    started = time.perf_counter()
    metrics.in_flight_requests.labels(method=method).inc()
    try:
        code = await call_next()
        status_code = str(code)
        return code
    finally:
        elapsed = time.perf_counter() - started
        route = extract_route_template(scope)
        metrics.in_flight_requests.labels(method=method).dec()
        metrics.request_duration_seconds.labels(method=method, route=route).observe(
            elapsed
        )
        metrics.requests_total.labels(
            method=method, route=route, status_code=status_code
        ).inc()
```

## 2. Explicit OpenTelemetry `TracerProvider` & Log-Trace Correlation

OpenTelemetry's global `trace.set_tracer_provider(...)` logs a warning and ignores subsequent calls in the same process. Construct `TracerProvider` + `BatchSpanProcessor(span_exporter)` explicitly inside `bootstrap.py`, inject `provider.get_tracer(service_name)` into `AppContext`, and guarantee `provider.shutdown()` on exit so buffered spans flush cleanly:

```python recipe tier=2 requires=3.12
from __future__ import annotations

from collections.abc import Generator, MutableMapping
from contextlib import contextmanager

from opentelemetry import trace
from opentelemetry.sdk.resources import SERVICE_NAME, SERVICE_VERSION, Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter

type EventDict = MutableMapping[str, object]


@contextmanager
def managed_tracer(
    *,
    service_name: str,
    service_version: str,
    exporter: SpanExporter,
) -> Generator[trace.Tracer, None, None]:
    resource = Resource.create(
        {SERVICE_NAME: service_name, SERVICE_VERSION: service_version}
    )
    provider = TracerProvider(resource=resource)
    provider.add_span_processor(BatchSpanProcessor(exporter))
    try:
        yield provider.get_tracer(service_name, service_version)
    finally:
        provider.shutdown()


def inject_otel_trace_ids(
    logger: object,
    method_name: str,
    event_dict: EventDict,
) -> EventDict:
    """Structlog processor attaching trace_id and span_id when a span is recording."""
    del logger, method_name
    span_ctx = trace.get_current_span().get_span_context()
    if span_ctx.is_valid:
        event_dict["trace_id"] = f"{span_ctx.trace_id:032x}"
        event_dict["span_id"] = f"{span_ctx.span_id:016x}"
    return event_dict
```

## 3. Canonical W3C `traceparent` + `X-Correlation-ID` Outbound `httpx` Helper

`py-observability` is the sole canonical owner of W3C `traceparent` and `X-Correlation-ID` outbound HTTP header propagation (`py-fastapi` and `py-data-http-io` reference this contract). Always URL-encode path segments with `urllib.parse.quote(segment, safe="")`, accept read-only `Mapping[str, str] | None` extra headers, and pass an explicit `httpx.Timeout`:

```python recipe tier=2 requires=3.12
from __future__ import annotations

from collections.abc import Mapping
from typing import Final
from urllib.parse import quote

import httpx
from opentelemetry import propagate, trace

DEFAULT_OUTBOUND_TIMEOUT: Final[httpx.Timeout] = httpx.Timeout(5.0, connect=2.0)


def build_propagated_headers(
    *,
    correlation_id: str,
    extra_headers: Mapping[str, str] | None = None,
) -> dict[str, str]:
    carrier: dict[str, str] = dict(extra_headers) if extra_headers is not None else {}
    carrier["X-Correlation-ID"] = correlation_id
    propagate.inject(carrier)
    return carrier


async def fetch_inventory_item(
    client: httpx.AsyncClient,
    tracer: trace.Tracer,
    *,
    sku: str,
    correlation_id: str,
    extra_headers: Mapping[str, str] | None = None,
) -> httpx.Response:
    encoded_sku = quote(sku, safe="")
    with tracer.start_as_current_span("inventory.fetch_item") as span:
        span.set_attribute("inventory.sku_present", bool(sku))
        headers = build_propagated_headers(
            correlation_id=correlation_id,
            extra_headers=extra_headers,
        )
        response = await client.get(
            f"/v1/inventory/items/{encoded_sku}",
            headers=headers,
            timeout=DEFAULT_OUTBOUND_TIMEOUT,
        )
        span.set_attribute("http.response.status_code", response.status_code)
        return response
```

## 4. Offline Span Assertions (`InMemorySpanExporter`) & Production Antipattern

Use `InMemorySpanExporter` + `SimpleSpanProcessor` **only inside `tests/`** (`sgconfig.yml` ignores `**/tests/**`, `**/test_*.py`, and `**/*_test.py`) for deterministic, zero-network span assertions:

```python recipe tier=2 requires=3.12
from __future__ import annotations

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter


def verify_span_attributes_offline() -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("billing-test")

    with tracer.start_as_current_span("order.authorize") as span:
        span.set_attribute("order.currency", "USD")

    spans = exporter.get_finished_spans()
    assert len(spans) == 1
    assert spans[0].name == "order.authorize"
    assert spans[0].attributes is not None
    assert spans[0].attributes.get("order.currency") == "USD"
    provider.shutdown()
```

Never register `SimpleSpanProcessor` or `ConsoleSpanExporter` in production modules (`obs-no-simple-span-processor-in-prod`):

```python antipattern rule=obs-no-simple-span-processor-in-prod
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import ConsoleSpanExporter, SimpleSpanProcessor

# BAD: SimpleSpanProcessor blocks the request thread on every finished span
prod_provider = TracerProvider()
prod_provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))
```
