"""Thin `127.0.0.1` HTTP transport for `GatewaySession` (one path, POST only).

All policy lives in `gateway.GatewaySession.handle`. This module only moves bytes. It
never logs a request line, a header, or a body.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Final

from expression import Error, Ok

from artagon_eval_core.domain.errors import EvalError, EvalResult, map_error_to_exit_code
from artagon_eval_core.domain.primitives import static_redacted_literal
from artagon_eval_skillopt._common import tamper
from artagon_eval_skillopt.gateway import LOOPBACK_HOST, GatewayBind, GatewaySession
from artagon_eval_skillopt.reflect_policy import MAX_REQUEST_BYTES

REFLECT_PATH: Final = "/v1/reflect"
CLIENT_READ_TIMEOUT: Final = 5.0

type Reply = tuple[int, bytes]


class _QuietThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request: object, client_address: object) -> None:
        del request, client_address


def _json(payload: dict[str, object]) -> bytes:
    return json.dumps(payload, sort_keys=True).encode("utf-8")


def _error_reply(status: int, error: EvalError) -> Reply:
    return status, _json(
        {
            "ok": False,
            "reason_code": error.reason_code,
            "exit_code": int(map_error_to_exit_code(error)),
            "error": str(error.message),
        }
    )


def _declared_length(header: str | None) -> int:
    """Declared body length; `-1` when it is absent, malformed, or negative."""
    text = (header or "").strip()
    if len(text) > len(str(MAX_REQUEST_BYTES)) or not text.isascii() or not text.isdigit():
        return -1
    return int(text)


def serve_request(
    session: GatewaySession,
    path: str,
    authorization: str | None,
    content_length: str | None,
    read: Callable[[int], bytes],
) -> Reply:
    """Status and JSON body for one POST. The body is read only after the length check."""
    if path != REFLECT_PATH:
        return 404, _json({"ok": False, "reason_code": "not_found"})
    bearer = authorization or ""
    admitted = session.admit(bearer)
    if isinstance(admitted, Error):
        status = 401 if admitted.error.reason_code == "gateway_bearer_rejected" else 403
        return _error_reply(status, admitted.error)
    return _read_and_reflect(session, bearer, _declared_length(content_length), read)


def _read_and_reflect(
    session: GatewaySession, authorization: str, length: int, read: Callable[[int], bytes]
) -> Reply:
    if length < 0 or length > MAX_REQUEST_BYTES:
        return 413, _json({"ok": False, "reason_code": "gateway_request_too_large"})
    data = read(length)
    if len(data) != length:
        return 400, _json({"ok": False, "reason_code": "gateway_request_incomplete"})
    return _reflect_reply(session, authorization, data)


def _reflect_reply(session: GatewaySession, authorization: str, data: bytes) -> Reply:
    result = session.handle(authorization, data)
    match result:
        case Ok(response):
            return 200, _json(
                {
                    "ok": True,
                    "text": str(response.text),
                    "model": response.model.default_value(None),
                    "launches_remaining": response.launches_remaining,
                    "verified_trajectories": response.verified_trajectories,
                    "test_executions": response.test_executions,
                }
            )
        case Error(error):
            return _error_reply(403, error)


def _handler_for(session: GatewaySession) -> type[BaseHTTPRequestHandler]:
    class _Handler(BaseHTTPRequestHandler):
        timeout = CLIENT_READ_TIMEOUT

        def do_POST(self) -> None:
            peer = str(self.client_address[0])
            status, body = (
                serve_request(
                    session,
                    self.path.split("?", 1)[0],
                    self.headers.get("Authorization"),
                    self.headers.get("Content-Length"),
                    self.rfile.read,
                )
                if peer == LOOPBACK_HOST
                else (403, _json({"ok": False, "reason_code": "gateway_non_loopback_peer"}))
            )
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            _ = self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            del format, args  # Request lines are never logged.

    return _Handler


class LoopbackGateway:
    """Running gateway handle. `close()` is idempotent and releases the socket."""

    def __init__(self, server: _QuietThreadingHTTPServer) -> None:
        self._server = server
        self._thread = threading.Thread(target=server.serve_forever, daemon=True)
        self._closed = False
        self._thread.start()

    @property
    def port(self) -> int:
        return int(self._server.server_address[1])

    @property
    def endpoint(self) -> str:
        return f"http://{LOOPBACK_HOST}:{self.port}{REFLECT_PATH}"

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5.0)


def start_loopback_gateway(
    session: GatewaySession, bind: GatewayBind
) -> EvalResult[LoopbackGateway]:
    """Bind `127.0.0.1` only. `GatewayBind` makes any other host unrepresentable."""
    try:
        server = _QuietThreadingHTTPServer((bind.host, bind.port), _handler_for(session))
    except OSError:
        return Error(
            tamper(
                "gateway_bind_failed",
                static_redacted_literal("Loopback gateway could not bind 127.0.0.1"),
            )
        )
    return Ok(LoopbackGateway(server))
