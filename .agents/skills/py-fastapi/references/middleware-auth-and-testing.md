# Pure ASGI Middleware, JWT Session Auth, Streaming, and ASGI Testing

## Contents

- [1. Protocol-Typed Pure ASGI Middleware](#1-protocol-typed-pure-asgi-middleware)
- [2. JWT and Session Auth With PyJWT, joserfc, and SessionHandle](#2-jwt-and-session-auth-with-pyjwt-joserfc-and-sessionhandle)
- [3. Async Streaming, SSE Backpressure, and 202 Outbox Delegation](#3-async-streaming-sse-backpressure-and-202-outbox-delegation)
- [4. Async ASGI Testing With LifespanManager and ASGITransport](#4-async-asgi-testing-with-lifespanmanager-and-asgitransport)

## 1. Protocol-Typed Pure ASGI Middleware

Never subclass `starlette.middleware.base.BaseHTTPMiddleware`. It buffers
streaming and SSE responses in memory, adds task-group overhead on every
request, and breaks `ContextVar` mutation visibility across middleware boundaries.
Write pure ASGI middleware callables typed against `ASGIApp`, `Scope`, `Receive`,
and `Send` (cite `py-observability` for `structlog` `bound_contextvars` and W3C
`traceparent` propagation).

```python recipe tier=2 requires=3.12
from __future__ import annotations

import re
from contextvars import ContextVar
from typing import Final, cast, final
from uuid import uuid4

from starlette.types import ASGIApp, Message, Receive, Scope, Send

REQUEST_ID_VAR: ContextVar[str] = ContextVar("request_id", default="unbound")
_REQ_ID_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def _read_request_id(scope: Scope) -> str:
    raw_headers = scope.get("headers")
    if isinstance(raw_headers, list):
        for item in raw_headers:
            pair = cast(tuple[bytes, bytes], item)
            if pair[0].lower() == b"x-request-id":
                val = pair[1].decode("latin-1").strip()
                if _REQ_ID_RE.fullmatch(val) is not None:
                    return val
                break
    return str(uuid4())


@final
class RequestIdAsgiMiddleware:
    __slots__ = ("_app",)

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self._app(scope, receive, send)
            return

        req_id = _read_request_id(scope)

        async def _send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                kept = [
                    cast(tuple[bytes, bytes], h)
                    for h in message.get("headers", [])
                    if cast(tuple[bytes, bytes], h)[0].lower() != b"x-request-id"
                ]
                kept.append((b"x-request-id", req_id.encode("ascii")))
                message["headers"] = kept
            await send(message)

        token = REQUEST_ID_VAR.set(req_id)
        try:
            await self._app(scope, receive, _send_wrapper)
        finally:
            REQUEST_ID_VAR.reset(token)
```

## 2. JWT and Session Auth With PyJWT, joserfc, and SessionHandle

`py-fastapi` is the sole canonical owner of HTTP JWT and session authentication
(password hashing with `argon2-cffi` and `SealedSecret` belong to `py-security`).
Never use unmaintained `python-jose` (affected by algorithm-confusion and DoS
CVEs). Verify tokens strictly with `PyJWT` (`jwt`) or `joserfc`, pin explicit
asymmetric algorithms (`EdDSA` or `RS256`, never trusting the token header `alg`
or allowing `"none"`), enforce `iss`, `aud`, `exp`, and `iat`, and mint a
phantom-typed `SessionHandle[Verified]` witness so downstream handlers cannot be
called with unverified credentials.

```python recipe tier=2 requires=3.12
from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, final
from uuid import UUID

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from joserfc import jwt as jose_jwt
from joserfc.jwk import KeySet

_BEARER = HTTPBearer(auto_error=False)
_MINT_GUARD: object = object()


@final
class Unverified:
    pass


@final
class Verified:
    pass


@final
class SessionHandle[StateT: (Unverified, Verified)]:
    __slots__ = ("_scopes", "_subject", "_tenant_id")

    def __init__(
        self,
        *,
        _guard: object,
        subject: str,
        tenant_id: UUID,
        scopes: frozenset[str],
    ) -> None:
        if _guard is not _MINT_GUARD:
            raise PermissionError("Mint SessionHandle via verify_pyjwt_bearer")
        self._subject = subject
        self._tenant_id = tenant_id
        self._scopes = scopes

    @property
    def subject(self) -> str:
        return self._subject

    @property
    def tenant_id(self) -> UUID:
        return self._tenant_id

    @property
    def scopes(self) -> frozenset[str]:
        return self._scopes


def verify_pyjwt_bearer(
    raw_token: str,
    *,
    public_pem: str,
    issuer: str,
    audience: str,
) -> SessionHandle[Verified]:
    claims: dict[str, object] = jwt.decode(
        raw_token,
        public_pem,
        algorithms=["EdDSA", "RS256"],
        issuer=issuer,
        audience=audience,
        options={"require": ["exp", "iat", "iss", "aud", "sub"]},
    )
    raw_scopes = claims.get("scope", "")
    scopes = (
        frozenset(raw_scopes.split()) if isinstance(raw_scopes, str) else frozenset()
    )
    return SessionHandle[Verified](
        _guard=_MINT_GUARD,
        subject=str(claims["sub"]),
        tenant_id=UUID(str(claims["tenant_id"])),
        scopes=scopes,
    )


def verify_joserfc_bearer(
    raw_token: str,
    *,
    key_set: KeySet,
    issuer: str,
    audience: str,
) -> SessionHandle[Verified]:
    token_obj = jose_jwt.decode(raw_token, key_set, algorithms=["EdDSA", "RS256"])
    registry = jose_jwt.JWTClaimsRegistry(
        now=int(datetime.now(UTC).timestamp()),
        iss={"essential": True, "value": issuer},
        aud={"essential": True, "value": audience},
        sub={"essential": True},
        exp={"essential": True},
    )
    registry.validate(token_obj.claims)
    return SessionHandle[Verified](
        _guard=_MINT_GUARD,
        subject=str(token_obj.claims["sub"]),
        tenant_id=UUID(str(token_obj.claims["tenant_id"])),
        scopes=frozenset(),
    )


async def require_verified_session(
    request: Request,
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_BEARER)],
) -> SessionHandle[Verified]:
    if creds is None or creds.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        return verify_pyjwt_bearer(
            creds.credentials,
            public_pem=request.state.jwt_public_pem,
            issuer="https://auth.example.com",
            audience="orders-api",
        )
    except (jwt.PyJWTError, ValueError, KeyError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


type VerifiedSessionDep = Annotated[
    SessionHandle[Verified],
    Depends(require_verified_session),
]
```

## 3. Async Streaming, SSE Backpressure, and 202 Outbox Delegation

- **Server-Sent Events (`text/event-stream`):** Stream bounded async iterators
  through `StreamingResponse`, check `await request.is_disconnected()` between
  frames, close async iterators deterministically (`contextlib.aclosing` in
  `py-concurrency`), and **always re-raise `asyncio.CancelledError`** (`py-errors`).
- **Ephemeral vs durable background work:** FastAPI `BackgroundTasks` runs
  in-process after response send and loses tasks on pod restart or OOM. Never
  pair `BackgroundTasks` with `202 Accepted` durable workflows; persist a
  Transactional Outbox row and poll a status resource (`py-durable-jobs`).

```python recipe tier=2 requires=3.12
from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import aclosing

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

router = APIRouter(prefix="/v1/events", tags=["events"])


async def _encode_sse_frames(
    request: Request,
    source: AsyncIterator[dict[str, object]],
) -> AsyncIterator[bytes]:
    try:
        async with aclosing(source) as stream:
            async for event in stream:
                if await request.is_disconnected():
                    break
                body = json.dumps(event, separators=(",", ":"), sort_keys=True)
                yield f"event: update\ndata: {body}\n\n".encode()
    except asyncio.CancelledError:
        raise


@router.get("/stream")
async def stream_updates(request: Request) -> StreamingResponse:
    source: AsyncIterator[dict[str, object]] = request.state.event_feed()
    return StreamingResponse(
        _encode_sse_frames(request, source),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
```

## 4. Async ASGI Testing With LifespanManager and ASGITransport

`httpx.ASGITransport(app=app)` dispatches HTTP scopes directly on the active
`asyncio` event loop (unlike synchronous `TestClient`, which spins up a separate
portal thread), **but `ASGITransport` does not emit ASGI `lifespan` startup or
shutdown events on its own**. Wrap `app` in `asgi_lifespan.LifespanManager` and
pass `manager.app` to `ASGITransport` so lifespan pools initialize and dispose
deterministically during tests, and assert OpenAPI 3.1 schema unity.

```python recipe tier=2 requires=3.12
from __future__ import annotations

from collections.abc import AsyncIterator

from asgi_lifespan import LifespanManager
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient


async def open_test_client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with LifespanManager(app) as manager:
        transport = ASGITransport(app=manager.app)
        async with AsyncClient(
            transport=transport,
            base_url="http://test.local",
        ) as client:
            yield client


def assert_unified_openapi_schemas(app: FastAPI) -> None:
    schema = app.openapi()
    components = schema.get("components", {}).get("schemas", {})
    split_names = [
        name
        for name in components
        if name.endswith(("-Input", "-Output"))
    ]
    if split_names:
        raise AssertionError(f"Split OpenAPI schemas detected: {split_names}")
```
