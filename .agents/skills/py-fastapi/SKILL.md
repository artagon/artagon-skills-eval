---
name: py-fastapi
description: "Builds Python HTTP routes in FastAPI and Starlette. Use when wiring APIRouter endpoints, Depends yield dependency cleanup, response_model or WireBodyDTO validate_python schemas, Query, Header, or Cookie DTOs, ASGI lifespan, RFC 9457 ProblemDetails Starlette 422 exception_handler, OpenAPI, ASGI middleware, SSE, PyJWT, joserfc, HTTPBearer, or SessionHandle JWT auth, and httpx ASGITransport. Do not use for Pydantic ADTs (py-pydantic-adts), error algebra (py-errors), worker queues (py-durable-jobs), or SQL persistence (py-persistence)."
license: Apache-2.0 AND MIT
compatibility: "Requires Python 3.12+, FastAPI 0.115+, Starlette 0.48+, Pydantic 2.12+."
metadata:
  owner: artagon
  version: "3.0.0"
---

# Python FastAPI 0.115+ Service Architecture

Design and verify FastAPI `0.115+` and Starlette `0.48+` HTTP boundaries as thin
Imperative Shells over pure Functional Cores. Every route parses untrusted wire
inputs into frozen ADTs, delegates business rules to pure functions or typed
ports, and maps outcomes to deterministic OpenAPI 3.1 and RFC 9457 responses.

## Reference & Asset Router

| Need | Resource |
| --- | --- |
| Typed ASGI `lifespan`, `WireBodyDTO` strictness, `Query()`/`Header()`/`Cookie()` DTOs, RFC 9457 `422` & `DomainError` handlers | [lifespan-dtos-and-errors.md](references/lifespan-dtos-and-errors.md) |
| Pure ASGI middleware, `PyJWT`/`joserfc` + `SessionHandle` auth, SSE backpressure, `LifespanManager` + `ASGITransport` tests | [middleware-auth-and-testing.md](references/middleware-auth-and-testing.md) |
| FastAPI domain inspection checklist, `fastapi-*` severity table, and false positives not to flag | [review-lens.md](references/review-lens.md) |
| Standalone `mypy --strict` + `basedpyright` verified module (`WireBodyDTO`, `ProblemDetails`, `SessionHandle`, ASGI middleware) | [fastapi_reference.py](assets/fastapi_reference.py) |
| Executable per-skill `ast-grep` rule pack (`4` `fastapi-*` rules + tests + snapshots) | [sgconfig.yml](assets/ast-grep/sgconfig.yml) |

## Non-Negotiable Architecture Rules

1. **Typed ASGI `lifespan` Over `@app.on_event` or Prod `dependency_overrides`:**
   Construct shared pools (`httpx.AsyncClient`, database `async_sessionmaker`,
   `AppContext` built by `py-config` `bootstrap.py`) inside a single
   `@asynccontextmanager async def lifespan(app: FastAPI)` yielding a `ReadOnly`
   `TypedDict` (cite `py-concurrency` for `AsyncExitStack` multi-resource
   teardown). Never mutate untyped `app.state` globals, never use deprecated
   `@app.on_event`, and never call `app.dependency_overrides` in production.
2. **Two-Step `WireBodyDTO` -> `FrozenModel` Strictness Seam:**
   FastAPI decodes JSON via `await request.json()` and calls
   `TypeAdapter.validate_python(...)` in **Python mode**, not `validate_json`.
   Putting `strict=True` directly on a body DTO rejects valid JSON strings for
   `UUID`, `StrEnum`, and `datetime`, and JSON lists for `tuple` with HTTP `422`.
   Parse request bodies with `WireBodyDTO` (`strict=False, extra="forbid"`, plus
   `StrictInt`/`StrictBool` scalars), then call `.to_domain()` into a strict
   `FrozenModel` (`py-pydantic-adts`). Use `PersistentMap` on response DTOs so
   OpenAPI 3.1 emits one unified schema without `-Input`/`-Output` splits.
3. **Explicit `Query()`, `Header()`, and `Cookie()` Parameter Models:**
   Bind closed parameter models with `Annotated[FilterDTO, Query()]`,
   `Header()`, or `Cookie()`. Never bind parameter DTOs with empty `Depends()`,
   which misclassifies `tuple`/`list` fields as JSON bodies on `GET` routes and
   ignores `extra="forbid"` on unknown query parameters.
4. **Single RFC 9457 `ProblemDetails` `422` Handler Delegating to `py-errors`:**
   FastAPI's default `RequestValidationError` handler echoes raw `input` secrets
   and rejected `extra="forbid"` key names. Register one global handler returning
   `application/problem+json` with `status.HTTP_422_UNPROCESSABLE_CONTENT`
   (Starlette `>= 0.48.0`, or numeric `422` for cross-version safety) and invoke
   `public_validation_errors` owned by `py-errors` instead of writing custom
   `loc` walkers.
5. **Pure ASGI Middleware, `PyJWT`/`joserfc` Auth, and True Async Tests:**
   Write protocol-typed ASGI middleware (`ASGIApp`, `Scope`, `Receive`, `Send`)
   instead of `BaseHTTPMiddleware` (which buffers SSE streams). Verify tokens
   with `PyJWT` or `joserfc` (never unmaintained CVE-affected `python-jose`),
   minting a phantom `SessionHandle` capability witness. Never decorate
   `async def` with `@lru_cache`. Delegate durable `202 Accepted` work to
   transactional outboxes (`py-durable-jobs`), never `BackgroundTasks`. Test
   async routes with `LifespanManager` and `httpx.AsyncClient` over
   `ASGITransport`.

## Canonical Route & Lifespan Shell

```python recipe tier=2 requires=3.12
from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from enum import StrEnum
from typing import Annotated, ClassVar, TypedDict, assert_never
from uuid import UUID

import httpx
from app.domain.errors import (
    Err,
    Ok,
    OrderError,
    project_validation_items,
    public_validation_errors,
)
from app.domain.models import CreateOrderCommand, OrderSummary
from app.domain.services import place_order
from app.ports.context import AppContext
from fastapi import APIRouter, Depends, FastAPI, Query, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictInt,
    ValidationError,
)
from typing_extensions import ReadOnly


def _reject_bool(value: object) -> object:
    if isinstance(value, bool):
        raise ValueError("Boolean is not a valid integer")
    return value


class OrderChannel(StrEnum):
    WEB = "web"
    PARTNER = "partner"


class LifespanState(TypedDict):
    ctx: ReadOnly[AppContext]
    http_client: ReadOnly[httpx.AsyncClient]


class WireBodyDTO(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(
        frozen=True,
        extra="forbid",
        strict=False,
        validate_default=True,
        revalidate_instances="always",
    )


class CreateOrderWireDTO(WireBodyDTO):
    order_id: UUID
    channel: OrderChannel
    quantity: Annotated[StrictInt, Field(ge=1, le=500)]
    skus: tuple[str, ...] = Field(min_length=1)

    def to_domain(self) -> CreateOrderCommand:
        return CreateOrderCommand(
            order_id=self.order_id,
            channel=self.channel.value,
            quantity=self.quantity,
            skus=self.skus,
        )


class OrderQueryDTO(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(
        frozen=True,
        extra="forbid",
        strict=False,
    )

    channel: OrderChannel | None = None
    limit: Annotated[int, BeforeValidator(_reject_bool), Field(ge=1, le=100)] = 25
    tags: tuple[str, ...] = ()


def get_app_context(request: Request) -> AppContext:
    ctx: AppContext = request.state.ctx
    return ctx


router = APIRouter(prefix="/v1/orders", tags=["orders"])


@router.post(
    "",
    response_model=OrderSummary,
    status_code=status.HTTP_201_CREATED,
)
async def create_order_route(
    body: CreateOrderWireDTO,
    ctx: Annotated[AppContext, Depends(get_app_context)],
) -> OrderSummary | JSONResponse:
    outcome = await place_order(ctx, body.to_domain())
    match outcome:
        case Ok(value=summary):
            return summary
        case Err(error=OrderError.DUPLICATE_ORDER):
            return JSONResponse(
                status_code=status.HTTP_409_CONFLICT,
                media_type="application/problem+json",
                content={
                    "type": "https://problems.example.com/duplicate-order",
                    "title": "Duplicate Order",
                    "status": 409,
                    "detail": f"Order {body.order_id} already exists",
                },
            )
    assert_never(outcome)


@router.get("")
async def list_orders_route(
    filters: Annotated[OrderQueryDTO, Query()],
) -> dict[str, object]:
    return {
        "channel": filters.channel,
        "limit": filters.limit,
        "tags": list(filters.tags),
    }


def build_app(ctx: AppContext) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[LifespanState]:
        timeout = httpx.Timeout(5.0, connect=2.0)
        async with httpx.AsyncClient(timeout=timeout) as http_client:
            yield {"ctx": ctx, "http_client": http_client}

    app = FastAPI(title="Orders API", version="3.0.0", lifespan=lifespan)
    app.include_router(router)

    @app.exception_handler(RequestValidationError)
    async def _on_request_validation_error(
        request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        safe_errors = project_validation_items(
            exc.errors(),
            CreateOrderWireDTO,
            OrderQueryDTO,
            allow_http_roots=True,
        )
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            media_type="application/problem+json",
            content={
                "type": "https://problems.example.com/validation-error",
                "title": "Unprocessable Content",
                "status": 422,
                "detail": "Request validation failed",
                "instance": request.url.path,
                "errors": safe_errors,
            },
        )

    @app.exception_handler(ValidationError)
    async def _on_domain_validation_error(
        request: Request,
        exc: ValidationError,
    ) -> JSONResponse:
        safe_errors = public_validation_errors(exc, CreateOrderCommand)
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            media_type="application/problem+json",
            content={
                "type": "https://problems.example.com/validation-error",
                "title": "Unprocessable Content",
                "status": 422,
                "detail": "Domain command validation failed",
                "instance": request.url.path,
                "errors": safe_errors,
            },
        )

    return app
```

## Structural Anti-Patterns Enforced by `ast-grep`

Run `ast-grep scan --config plugins/artagon-python/skills/py-fastapi/assets/ast-grep/sgconfig.yml`
to block these four failure modes automatically:

```python antipattern rule=fastapi-no-bare-depends-dto
async def search_orders(filters: Annotated[OrderQueryDTO, Depends()]) -> list[str]:
    return list(filters.tags)
```

```python antipattern rule=fastapi-no-from-attributes-in-domain
class BrokenOrderReadDTO(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, from_attributes=True)
```

```python antipattern rule=fastapi-no-lru-cache-on-async
@lru_cache(maxsize=64)
async def fetch_jwks_cached(issuer: str) -> dict[str, str]:
    return await download_jwks(issuer)
```

```python antipattern rule=fastapi-no-deprecated-on-event-or-base-middleware
@app.on_event("startup")
async def init_globals() -> None:
    await connect_cache()
```
