---
name: py-observability
description: "Instruments Python services and CLIs with zero-Any stderr structlog JSON logging, ProcessorFormatter foreign bridges, Prometheus CollectorRegistry Histogram metrics, and OpenTelemetry spans. Use when configuring structured log scrubbing, 4xx INFO vs 5xx ERROR levels, bound_contextvars, X-Correlation-ID httpx propagation, LiteralString logger events, sync/async timing perf_counter duration_ms timers, W3C traceparent headers, or InMemorySpanExporter tests. Do not use for CLI stdout rendering (py-cli) or SealedSecret and RedactedStr types (py-security)."
license: Apache-2.0 AND MIT
compatibility: Requires Python 3.12+, structlog>=24.4, prometheus-client>=0.21, opentelemetry-sdk>=1.28, and httpx>=0.27.
metadata:
  owner: artagon
  version: "3.0.0"
---

# Python Zero-Any Structured Logging, Metrics & Tracing

Skill marker: `artagon-python/py-observability/v3`.

Configure zero-`Any` observability across Python `3.12+` services and CLIs: emit JSON-lines structured logs exclusively to `sys.stderr` with post-traceback secret scrubbing, bridge foreign stdlib loggers through `ProcessorFormatter`, bound Prometheus label cardinality, and wire explicit OpenTelemetry `TracerProvider` lifecycles with W3C `traceparent` propagation.

## Resource Router & Single-Owner Boundaries

| Need | Resource |
| --- | --- |
| Foreign stdlib `ProcessorFormatter` `stderr` bridge, `TypedLoggerPort` (`LiteralString` event slugs), and `capture_logs` / `capsys` `ExceptionGroup` redaction `pytest` recipes | [Structlog Pipeline & Stdlib Bridge](references/structlog-and-stdlib-bridge.md) |
| Factory-injected `CollectorRegistry` Golden Signals (`normalize_http_method`, `extract_route_template`), explicit OTel `TracerProvider` + `BatchSpanProcessor`, W3C `traceparent` `httpx` client, and `InMemorySpanExporter` tests | [Bounded Prometheus Metrics & OpenTelemetry](references/metrics-and-otel.md) |
| Dual-checker verified zero-`Any` post-`dict_tracebacks` scrubber processor and bounded HTTP label normalizers | [Log Scrubber & Metric Normalizers Module](assets/log_scrubber.py) |
| Executable per-skill `ast-grep` rule pack (`obs-*`) | [Observability ast-grep Config](assets/ast-grep/sgconfig.yml) |

Sibling single-owner boundaries (plain-text skill names):
- CLI `stdout` JSON/NDJSON envelopes, Rich `stderr` user diagnostics, and exit codes belong to `py-cli`.
- `SealedSecret`, `SecretUnsealKey`, `RedactedStr`, and `SecretVault` belong to `py-security` (`py-observability` consumes `SecretVault` structurally via `ScrubberLike`).
- `bootstrap.py` Composition Root startup wiring belongs to `py-config`; FastAPI ASGI lifespan/middleware integration belongs to `py-fastapi`.

## 1. Zero-`Any` `stderr` `structlog` Pipeline & Post-Traceback Redaction

Enforce five logging contracts on every process:
1. **Zero `Any` in processor signatures:** Define `type EventDict = MutableMapping[str, object]` so `mypy --strict` and `basedpyright` type-check processors without `Any`.
2. **`stderr`-only output:** Configure `structlog.WriteLoggerFactory(file=sys.stderr)` so `sys.stdout` stays reserved for `py-cli` machine payloads; never use `PrintLoggerFactory` without explicit `file=sys.stderr`, and never call `logging.basicConfig()` on default `stdout`.
3. **Post-`dict_tracebacks` redaction:** Place `structlog.processors.dict_tracebacks` **before** `make_scrub_processor(scrubber)` (`assets/log_scrubber.py`) so exception messages, nested `ExceptionGroup` `exceptions` stacks, and local frame metadata are scrubbed before `JSONRenderer()` runs.
4. **Canonical `LiteralString` event slugs & semantic levels:** Pass static `snake_case` / dotted event slugs (`log.info("payment.authorized", order_id=oid)`), never f-strings. Log expected client `4xx` outcomes at `INFO`/`WARNING` and reserve `ERROR` for unhandled or `5xx` server faults.
5. **Scoped correlation & monotonic durations:** Bind request metadata via `with structlog.contextvars.bound_contextvars(correlation_id=cid):` (which automatically unwinds on exit) and record elapsed durations with `time.perf_counter()`.

```python recipe tier=2 requires=3.12
from __future__ import annotations

import sys
import time
from collections.abc import AsyncGenerator, Callable, Generator, MutableMapping
from contextlib import asynccontextmanager, contextmanager
from typing import LiteralString, Protocol

import structlog

type EventDict = MutableMapping[str, object]


class ScrubberPort(Protocol):
    def scrub(self, raw: str) -> str: ...


class StructuredLoggerPort(Protocol):
    def info(self, event: LiteralString, **fields: object) -> None: ...
    def warning(self, event: LiteralString, **fields: object) -> None: ...
    def error(self, event: LiteralString, **fields: object) -> None: ...


def build_key_value_scrubber(
    scrubber: ScrubberPort,
) -> Callable[[object, str, EventDict], EventDict]:
    sensitive = (
        "password",
        "secret",
        "token",
        "api_key",
        "authorization",
        "cookie",
        "dsn",
    )

    def _processor(
        logger: object, method_name: str, event_dict: EventDict
    ) -> EventDict:
        del logger, method_name
        for key in list(event_dict):
            val = event_dict[key]
            lowered = key.lower()
            if any(marker in lowered for marker in sensitive):
                event_dict[key] = "[REDACTED]"
            elif isinstance(val, str):
                event_dict[key] = str(scrubber.scrub(val))
        return event_dict

    return _processor


def configure_stderr_structlog(scrubber: ScrubberPort) -> None:
    """Configure stderr JSON structlog; pair with assets/log_scrubber.py for stacks."""
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.dict_tracebacks,
            build_key_value_scrubber(scrubber),
            structlog.processors.JSONRenderer(sort_keys=True),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(20),
        logger_factory=structlog.WriteLoggerFactory(file=sys.stderr),
        cache_logger_on_first_use=True,
    )


@contextmanager
def timed_operation(
    log: StructuredLoggerPort,
    event: LiteralString,
    **fields: object,
) -> Generator[None, None, None]:
    started = time.perf_counter()
    try:
        yield
    finally:
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 3)
        log.info(event, duration_ms=elapsed_ms, **fields)


@asynccontextmanager
async def async_timed_operation(
    log: StructuredLoggerPort,
    event: LiteralString,
    **fields: object,
) -> AsyncGenerator[None, None]:
    started = time.perf_counter()
    try:
        yield
    finally:
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 3)
        log.info(event, duration_ms=elapsed_ms, **fields)
```

## 2. `ast-grep` Structural Rules (`obs-*`)

Run `ast-grep scan --config plugins/artagon-python/skills/py-observability/assets/ast-grep/sgconfig.yml` to enforce all three observability invariants:
- `obs-no-unsealed-value-in-logs`: Blocks `.get_secret_value()` and `.unseal(...)` inside `logger.*` / `log.*` calls.
- `obs-no-basicconfig-stdout-or-fstring-event`: Blocks `logging.basicConfig(...)` without `stream=sys.stderr`, `StreamHandler(sys.stdout)`, banned `PrintLoggerFactory()`, and f-string first positional event arguments on logger calls.
- `obs-no-simple-span-processor-in-prod`: Blocks synchronous `SimpleSpanProcessor(...)` and `ConsoleSpanExporter(...)` in production code (`tests/` is ignored by `sgconfig.yml`).

```python antipattern rule=obs-no-basicconfig-stdout-or-fstring-event
# BAD: f-string event destroys log aggregation cardinality and leaks raw values into event names
logger.error(f"Checkout failed for card_holder={customer_email}")
```

## Harmless invocation

Example: `py-observability check src/my_pkg/telemetry.py`.

Scan target modules read-only with `assets/ast-grep/sgconfig.yml` and inspect `structlog` factory targets, traceback redaction order, stdlib `ProcessorFormatter` bridges, Prometheus label bounds, and OpenTelemetry span processor lifecycles. Report `mutations=none`.

## Output contract

Return these items:
- `stderr`-only `structlog` + stdlib `ProcessorFormatter` pipeline with zero explicit `Any` and post-`dict_tracebacks` `SecretVault` scrubbing.
- Correlation and semantic level rules (`bound_contextvars`, `LiteralString` event slugs, `4xx` vs `5xx`, `Generator` / `AsyncGenerator` monotonic timers).
- Bounded Prometheus `CollectorRegistry` metrics (`normalize_http_method`, `extract_route_template`) and explicit OTel `TracerProvider` + `BatchSpanProcessor` + W3C `traceparent` propagation.
- Verification results (`capture_logs` / `capsys` `ExceptionGroup` redaction tests, `InMemorySpanExporter` span tests, `ast-grep`, `ruff`, `radon cc -n C`, `mypy --strict`, `basedpyright`).
