"""Loopback-only, bearer-authenticated OTLP/HTTP JSON sink writing redacted JSONL per trial.

The sink binds `127.0.0.1` or `::1` only; any other bind address fails closed with
`Error(IsolationTamperError)` (exit 5). Every stored line passes `SecretScrubberPort.scrub_json`
first, and span, byte, and body caps bound what one trial can write.
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
import socket
import threading
from collections.abc import Callable
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import MappingProxyType
from typing import Final

from expression import Error, Ok
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.types import JsonValue
from artagon_eval_core.ports.effects import SecretScrubberPort
from artagon_eval_core.shell.cassette_io import parse_json_text, thaw_json
from artagon_eval_core.shell.custody_fs import tamper

__all__ = ["LOOPBACK_BIND_HOSTS", "OtlpSink", "OtlpSinkLimits", "start_otlp_sink"]

LOOPBACK_BIND_HOSTS: Final[MappingProxyType[str, str]] = MappingProxyType(
    {"127.0.0.1": "127.0.0.1", "localhost": "127.0.0.1", "::1": "::1", "[::1]": "::1"}
)
_SIGNAL_FILES: Final[MappingProxyType[str, str]] = MappingProxyType(
    {
        "/v1/traces": "otel-spans.jsonl",
        "/v1/logs": "otel-logs.jsonl",
        "/v1/metrics": "otel-metrics.jsonl",
    }
)
_OK_BODY: Final[bytes] = b'{"partialSuccess":{}}'
_APPEND_FLAGS: Final[int] = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC

type _Reply = tuple[int, bytes]


@dataclass(frozen=True, slots=True)
class OtlpSinkLimits:
    max_body_bytes: int = 16_777_216
    max_records: int = 50_000
    max_file_bytes: int = 67_108_864


def _items(node: JsonValue, key: str) -> tuple[JsonValue, ...]:
    value = node.get(key) if isinstance(node, HashTrieMap) else None
    return value if isinstance(value, tuple) else ()


def _field(node: JsonValue, key: str) -> JsonValue:
    return node.get(key) if isinstance(node, HashTrieMap) else None


def _flatten_spans(payload: JsonValue) -> tuple[JsonValue, ...]:
    """One record per span: resource attributes, scope name, and the span object."""
    rows: list[JsonValue] = []
    for resource_spans in _items(payload, "resourceSpans"):
        attributes = _field(_field(resource_spans, "resource"), "attributes")
        for scope_spans in _items(resource_spans, "scopeSpans"):
            scope_name = _field(_field(scope_spans, "scope"), "name")
            for span in _items(scope_spans, "spans"):
                row: HashTrieMap[str, JsonValue] = HashTrieMap(
                    {"resource_attributes": attributes, "scope_name": scope_name, "span": span}
                )
                rows.append(row)
    return tuple(rows)


class _SinkState:
    """Authorization, bounds, redaction, and the append-only JSONL writer for one trial."""

    def __init__(
        self, trace_dir: Path, token: str, scrubber: SecretScrubberPort, limits: OtlpSinkLimits
    ) -> None:
        self._dir = trace_dir
        self._expected = f"Bearer {token}".encode()
        self._scrubber = scrubber
        self._limits = limits
        self._lock = threading.Lock()
        self._records = 0
        self._bytes = 0
        self._dropped = 0

    @property
    def counts(self) -> tuple[int, int]:
        with self._lock:
            return self._records, self._dropped

    def _authorized(self, header: str | None) -> bool:
        return hmac.compare_digest((header or "").encode("utf-8", "replace"), self._expected)

    def _length(self, header: str | None) -> int:
        """Declared body length; `-1` when it is absent, malformed, or negative."""
        text = (header or "").strip()
        return int(text) if text.isascii() and text.isdigit() else -1

    def _append(self, name: str, rows: tuple[JsonValue, ...]) -> None:
        lines = tuple(
            json.dumps(thaw_json(self._scrubber.scrub_json(row)), sort_keys=True).encode() + b"\n"
            for row in rows
        )
        with self._lock:
            kept: list[bytes] = []
            for line in lines:
                over = (
                    self._records >= self._limits.max_records
                    or self._bytes + len(line) > self._limits.max_file_bytes
                )
                if over:
                    self._dropped += 1
                    continue
                self._records += 1
                self._bytes += len(line)
                kept.append(line)
            if kept:
                fd = os.open(self._dir / name, _APPEND_FLAGS, 0o600)
                with os.fdopen(fd, "ab") as handle:
                    _ = handle.write(b"".join(kept))

    def _store(self, path: str, body: bytes) -> _Reply:
        try:
            parsed = parse_json_text(body.decode("utf-8"))
        except UnicodeDecodeError:
            return 400, b'{"error":"invalid_payload"}'
        if isinstance(parsed, Error):
            return 400, b'{"error":"invalid_payload"}'
        payload = parsed.ok
        rows = _flatten_spans(payload) if path == "/v1/traces" else (payload,)
        try:
            self._append(_SIGNAL_FILES[path], rows)
        except OSError:
            return 500, b'{"error":"write_failed"}'
        return 200, _OK_BODY

    def handle(
        self,
        path: str,
        authorization: str | None,
        content_length: str | None,
        read: Callable[[int], bytes],
    ) -> _Reply:
        """Status and body for one POST; nothing is read before the bearer token matches."""
        if path not in _SIGNAL_FILES:
            return 404, b'{"error":"not_found"}'
        if not self._authorized(authorization):
            return 401, b'{"error":"unauthorized"}'
        length = self._length(content_length)
        if length < 0:
            return 400, b'{"error":"invalid_length"}'
        if length > self._limits.max_body_bytes:
            return 413, b'{"error":"too_large"}'
        return self._store(path, read(length))


def _handler_for(state: _SinkState) -> type[BaseHTTPRequestHandler]:
    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            status, body = state.handle(
                self.path.split("?", 1)[0],
                self.headers.get("Authorization"),
                self.headers.get("Content-Length"),
                self.rfile.read,
            )
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            _ = self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            del format, args  # Request lines are not logged; the JSONL files are the record.

    return _Handler


class _V6Server(ThreadingHTTPServer):
    address_family = socket.AF_INET6


class OtlpSink:
    """Running sink handle; `bearer_token` is a secret and belongs only in the trial env."""

    def __init__(self, server: ThreadingHTTPServer, state: _SinkState, token: str) -> None:
        self._server = server
        self._state = state
        self._token = token
        self._thread = threading.Thread(target=server.serve_forever, daemon=True)
        self._closed = False
        self._thread.start()

    def __repr__(self) -> str:
        return f"OtlpSink(endpoint={self.endpoint!r})"

    @property
    def endpoint(self) -> str:
        host, port = str(self._server.server_address[0]), int(self._server.server_address[1])
        return f"http://[{host}]:{port}" if ":" in host else f"http://{host}:{port}"

    @property
    def bearer_token(self) -> str:
        return self._token

    @property
    def record_count(self) -> int:
        return self._state.counts[0]

    @property
    def dropped_count(self) -> int:
        return self._state.counts[1]

    def close(self) -> None:
        """Stop serving and release the socket; safe to call more than once."""
        if self._closed:
            return
        self._closed = True
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5.0)


def start_otlp_sink(
    *,
    trace_dir: Path,
    scrubber: SecretScrubberPort,
    host: str = "127.0.0.1",
    port: int = 0,
    limits: OtlpSinkLimits | None = None,
) -> EvalResult[OtlpSink]:
    """Bind a loopback sink for one trial; a non-loopback host is refused before any bind."""
    address = LOOPBACK_BIND_HOSTS.get(host.strip().lower())
    if address is None:
        return Error(tamper("otlp_non_loopback_bind"))
    if not trace_dir.is_dir() or trace_dir.is_symlink():
        return Error(tamper("otlp_trace_dir_invalid"))
    token = secrets.token_urlsafe(32)
    state = _SinkState(trace_dir, token, scrubber, limits or OtlpSinkLimits())
    server_type = _V6Server if ":" in address else ThreadingHTTPServer
    try:
        server = server_type((address, port), _handler_for(state))
    except OSError:
        return Error(tamper("otlp_bind_failed"))
    return Ok(OtlpSink(server, state, token))
