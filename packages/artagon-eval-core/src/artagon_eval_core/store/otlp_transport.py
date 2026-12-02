"""Send a single OTLP HTTP request without redirects or ambient proxies."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import closing
from http.client import HTTPException, HTTPResponse
from ipaddress import ip_address
from urllib.parse import urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from expression import Error, Ok

from artagon_eval_core.domain.errors import EvalResult, IsolationTamperError
from artagon_eval_core.domain.primitives import static_redacted_literal


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(
        self, req: Request, fp: object, code: int, msg: str, headers: object, newurl: str
    ) -> None:
        del req, fp, code, msg, headers, newurl
        return


def _invalid(text: str) -> bool:
    return not text or any(ord(ch) < 33 or ord(ch) == 127 for ch in text)


def _hostname(host: str, remote: bool) -> str:
    if remote is True:
        return host
    local = "127.0.0.1" if host.lower() == "localhost" else host
    if not ip_address(local).is_loopback:
        raise ValueError
    return local


def _target(endpoint: str, remote: bool) -> str:
    if _invalid(endpoint):
        raise ValueError
    url = urlsplit(endpoint)
    host = url.hostname
    if not host or url.scheme not in ("http", "https") or url.username is not None or url.fragment:
        raise ValueError
    host = _hostname(host, remote)
    authority = f"[{host}]" if ":" in host else host
    if url.port is not None:
        authority += f":{url.port}"
    return urlunsplit((url.scheme, authority, url.path, url.query, ""))


def _headers(content_type: str, bearer: str | None) -> dict[str, str]:
    headers = {"Content-Type": content_type}
    if bearer is not None:
        if _invalid(bearer):
            raise ValueError
        headers["Authorization"] = "Bearer " + bearer
    return headers


def _post(request: Request) -> None:
    opener = build_opener(ProxyHandler({}), _NoRedirectHandler())
    open_request: Callable[..., object] = opener.open
    response = open_request(request, timeout=10)
    if not isinstance(response, HTTPResponse):
        raise TypeError
    with closing(response):
        if not 200 <= response.status < 300:
            raise OSError


def send_otlp(
    endpoint: str,
    body: bytes,
    content_type: str,
    *,
    allow_remote_export: bool,
    bearer_token: str | None,
) -> EvalResult[None]:
    try:
        target = _target(endpoint, allow_remote_export)
        headers = _headers(content_type, bearer_token)
        # _target permits only HTTP(S), disables redirects, and pins local hosts.
        _post(Request(target, data=body, headers=headers, method="POST"))  # noqa: S310
    except (OSError, ValueError, TypeError, HTTPException):
        return Error(
            IsolationTamperError(
                reason_code="otlp_export_failed",
                message=static_redacted_literal("OTLP request refused or failed"),
            )
        )
    return Ok(None)
