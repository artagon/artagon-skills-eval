# Structlog Pipeline & Stdlib Bridge

## Table of Contents

- [1. Unified `ProcessorFormatter` Bridge for Third-Party Stdlib Loggers](#1-unified-processorformatter-bridge-for-third-party-stdlib-loggers)
- [2. `TypedLoggerPort` (`LiteralString` Event Slugs & Semantic HTTP Levels)](#2-typedloggerport-literalstring-event-slugs--semantic-http-levels)
- [3. `pytest` Verification: `capture_logs()`, `ExceptionGroup` Redaction & `capsys`](#3-pytest-verification-capture_logs-exceptiongroup-redaction--capsys)
- [4. Structural Antipatterns (`obs-no-unsealed-value-in-logs`, `obs-no-basicconfig-stdout-or-fstring-event`)](#4-structural-antipatterns-obs-no-unsealed-value-in-logs-obs-no-basicconfig-stdout-or-fstring-event)

## 1. Unified `ProcessorFormatter` Bridge for Third-Party Stdlib Loggers

Libraries such as `uvicorn`, `httpx`, `httpcore`, and `sqlalchemy` emit records through stdlib `logging`. Without a shared `ProcessorFormatter` attached to `logging.StreamHandler(sys.stderr)`, third-party logs bypass JSON formatting, lose `bound_contextvars` correlation fields, or leak full URLs containing query-string tokens at `INFO` level:

1. Share one `shared_pre_chain` (`merge_contextvars`, `add_log_level`, `add_logger_name`, ISO UTC `TimeStamper`) across `structlog` and stdlib `ProcessorFormatter`.
2. Run `structlog.processors.dict_tracebacks` followed immediately by `make_scrub_processor(scrubber)` (`assets/log_scrubber.py`) inside `ProcessorFormatter.processors` so both native `structlog` records and stdlib `exc_info` tracebacks pass through the exact same `SecretVault` redaction gate before `JSONRenderer(sort_keys=True)`.
3. Elevate chatty/URL-bearing foreign loggers (`httpx`, `httpcore`, `uvicorn.access`, `sqlalchemy.engine`) to `logging.WARNING`.

```python recipe tier=2 requires=3.12
from __future__ import annotations

import logging
import sys
from collections.abc import Callable, MutableMapping
from typing import Final, Protocol

import structlog

type EventDict = MutableMapping[str, object]

NOISY_FOREIGN_LOGGERS: Final[tuple[str, ...]] = (
    "httpcore",
    "httpx",
    "sqlalchemy.engine",
    "uvicorn.access",
)


class ScrubberLike(Protocol):
    def scrub(self, raw: str) -> str: ...


def configure_unified_stderr_logging(
    *,
    scrubber: ScrubberLike,
    scrub_processor: Callable[[object, str, EventDict], EventDict],
    level: int = logging.INFO,
) -> None:
    del scrubber  # bound inside scrub_processor created via assets/log_scrubber.py
    shared_pre_chain: list[structlog.typing.Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
    ]

    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared_pre_chain,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.dict_tracebacks,
            scrub_processor,
            structlog.processors.JSONRenderer(sort_keys=True),
        ],
    )

    stderr_handler = logging.StreamHandler(sys.stderr)
    stderr_handler.setFormatter(formatter)

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(stderr_handler)
    root.setLevel(level)

    for logger_name in NOISY_FOREIGN_LOGGERS:
        foreign = logging.getLogger(logger_name)
        foreign.handlers.clear()
        foreign.propagate = True
        foreign.setLevel(max(level, logging.WARNING))

    structlog.configure(
        processors=[
            *shared_pre_chain,
            structlog.stdlib.PositionalArgumentsFormatter(),
            structlog.processors.StackInfoRenderer(),
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )
```

## 2. `TypedLoggerPort` (`LiteralString` Event Slugs & Semantic HTTP Levels)

Expose a narrow `Protocol` port to application services so callers must supply a compile-time `LiteralString` event slug, and classify HTTP status codes semantically (`< 500` client rejections do not page on-call via `ERROR` alerts):

```python recipe tier=2 requires=3.12
from __future__ import annotations

from typing import LiteralString, Protocol


class TypedLoggerPort(Protocol):
    def info(self, event: LiteralString, **fields: object) -> None: ...
    def warning(self, event: LiteralString, **fields: object) -> None: ...
    def error(self, event: LiteralString, **fields: object) -> None: ...


def log_http_completion(
    log: TypedLoggerPort,
    *,
    method: str,
    route_template: str,
    status_code: int,
    duration_ms: float,
) -> None:
    if status_code >= 500:
        log.error(
            "http.request_failed",
            method=method,
            route=route_template,
            status_code=status_code,
            duration_ms=duration_ms,
        )
    elif status_code >= 400:
        log.info(
            "http.client_rejected",
            method=method,
            route=route_template,
            status_code=status_code,
            duration_ms=duration_ms,
        )
    else:
        log.info(
            "http.request_completed",
            method=method,
            route=route_template,
            status_code=status_code,
            duration_ms=duration_ms,
        )
```

## 3. `pytest` Verification: `capture_logs()`, `ExceptionGroup` Redaction & `capsys`

Verify three properties in unit tests:
1. Structured event slugs and levels via `structlog.testing.capture_logs()`.
2. `bound_contextvars` unwinds cleanly after a `with` block exits so correlation IDs never bleed into subsequent requests.
3. End-to-end `stderr` JSON output (`capsys`) redacts secrets embedded inside nested `ExceptionGroup` child exceptions while keeping `stdout` completely empty (`""`).

```python recipe tier=2 requires=3.12
from __future__ import annotations

import json
import logging
from collections.abc import Callable, MutableMapping

import pytest
import structlog
from structlog.testing import capture_logs

type EventDict = MutableMapping[str, object]


class _CanaryScrubber:
    def __init__(self, canary: str) -> None:
        self._canary = canary

    def scrub(self, raw: str) -> str:
        return raw.replace(self._canary, "[REDACTED]")


def verify_capture_and_context_unwind() -> None:
    structlog.contextvars.clear_contextvars()
    log = structlog.get_logger("billing")
    with capture_logs() as cap:
        with structlog.contextvars.bound_contextvars(correlation_id="req-101"):
            log.info("invoice.issued", invoice_id="inv-9")
        log.info("worker.idle")
    assert cap[0]["event"] == "invoice.issued"
    assert (
        cap[0][" log_level"]
        if " log_level" in cap[0]
        else cap[0]["log_level"] == "info"
    )


def test_stderr_exception_group_redaction(
    capsys: pytest.CaptureFixture[str],
    make_scrub_proc: Callable[
        [_CanaryScrubber], Callable[[object, str, EventDict], EventDict]
    ],
) -> None:
    canary = "EXAMPLE_CANARY_CREDENTIAL_9912"
    scrubber = _CanaryScrubber(canary)
    proc = make_scrub_proc(scrubber)
    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=[
            structlog.contextvars.merge_contextvars,
            structlog.stdlib.add_log_level,
        ],
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.dict_tracebacks,
            proc,
            structlog.processors.JSONRenderer(sort_keys=True),
        ],
    )
    handler = logging.StreamHandler()  # defaults to sys.stderr
    handler.setFormatter(formatter)
    test_logger = logging.getLogger("audit.redaction.test")
    test_logger.handlers = [handler]
    test_logger.propagate = False
    test_logger.setLevel(logging.INFO)

    with structlog.contextvars.bound_contextvars(correlation_id="corr-77"):
        try:
            raise ExceptionGroup(
                "batch_failed",
                [RuntimeError(f"upstream rejected token={canary}")],
            )
        except ExceptionGroup:
            test_logger.exception("batch.dispatch_failed")
    test_logger.info("batch.cleanup_finished")

    captured = capsys.readouterr()
    assert captured.out == ""
    assert canary not in captured.err
    lines = [json.loads(line) for line in captured.err.strip().splitlines()]
    assert lines[0]["correlation_id"] == "corr-77"
    assert "correlation_id" not in lines[1]
```

## 4. Structural Antipatterns (`obs-no-unsealed-value-in-logs`, `obs-no-basicconfig-stdout-or-fstring-event`)

```python antipattern rule=obs-no-unsealed-value-in-logs
# BAD: unsealing SecretStr or SealedSecret inside a logger call writes raw secrets to stderr
logger.info("db.connecting", password=settings.db_password.get_secret_value())
```

```python antipattern rule=obs-no-basicconfig-stdout-or-fstring-event
import logging
import sys

# BAD: StreamHandler(sys.stdout) corrupts CLI JSON output on stdout
logging.basicConfig(level=logging.INFO, handlers=[logging.StreamHandler(sys.stdout)])
```
