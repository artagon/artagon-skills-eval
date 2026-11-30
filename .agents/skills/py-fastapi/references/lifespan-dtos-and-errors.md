# Lifespan State, Wire-to-Domain DTOs, and RFC 9457 Error Boundaries

## Contents

- [1. Typed ASGI Lifespan and Dependency Wiring](#1-typed-asgi-lifespan-and-dependency-wiring)
- [2. FastAPI Boundary Strictness Matrix and OpenAPI 3.1 Parity](#2-fastapi-boundary-strictness-matrix-and-openapi-31-parity)
- [3. RFC 9457 ProblemDetails and Delegated 422 Redaction](#3-rfc-9457-problemdetails-and-delegated-422-redaction)

## 1. Typed ASGI Lifespan and Dependency Wiring

Starlette `0.48+` and FastAPI `0.115+` copy every key yielded by a `lifespan`
async context manager onto `request.state` per request. Type the yielded mapping
with `TypedDict` and `typing_extensions.ReadOnly` so dependencies extract frozen
ports without global singletons, `@app.on_event` hooks, or production
`app.dependency_overrides` abuse.

- **Composition root boundary:** Construct `AppContext` (owned by
  `py-functional-arch`) inside `bootstrap.py` (owned by `py-config`), and stack
  dynamic async pools via `AsyncExitStack` (owned by `py-concurrency`).
- **Connection pooling:** Never instantiate `httpx.AsyncClient()` per request
  inside a route handler; share one lifespan-managed `AsyncClient` with explicit
  connect and read timeouts so TLS keep-alive pools stay warm.
- **No `@lru_cache` on coroutines:** Never decorate an `async def` dependency or
  helper with `@lru_cache` or `@cache`—`functools` caches the single-use
  coroutine object, crashing the second caller with `RuntimeError`.

```python recipe tier=2 requires=3.12
from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Annotated, TypedDict

import httpx
from fastapi import Depends, FastAPI, Request
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from typing_extensions import ReadOnly


class LifespanResources(TypedDict):
    http_client: ReadOnly[httpx.AsyncClient]
    session_factory: ReadOnly[async_sessionmaker[AsyncSession]]


def make_lifespan(
    engine: AsyncEngine,
) -> tuple[FastAPI, async_sessionmaker[AsyncSession]]:
    session_factory = async_sessionmaker(
        engine, expire_on_commit=False, autoflush=False,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[LifespanResources]:
        async with AsyncExitStack() as stack:
            client = await stack.enter_async_context(
                httpx.AsyncClient(timeout=httpx.Timeout(5.0, connect=2.0)),
            )
            stack.push_async_callback(engine.dispose)
            yield {"http_client": client, "session_factory": session_factory}

    app = FastAPI(title="BillingGateway", version="3.0.0", lifespan=lifespan)
    return app, session_factory


def get_http_client(request: Request) -> httpx.AsyncClient:
    client: httpx.AsyncClient = request.state.http_client
    return client


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    factory: async_sessionmaker[AsyncSession] = request.state.session_factory
    async with factory() as session:
        yield session


type HttpClientDep = Annotated[httpx.AsyncClient, Depends(get_http_client)]
type DbSessionDep = Annotated[AsyncSession, Depends(get_db_session)]
```

> **Trap:** Never decorate a FastAPI `yield` dependency (`get_db_session`) with
> `@asynccontextmanager`. FastAPI expects an undecorated async generator
> function; `@asynccontextmanager` wraps it into a helper returning an unentered
> `_AsyncGeneratorContextManager` and raises `AttributeError` at route time.

## 2. FastAPI Boundary Strictness Matrix and OpenAPI 3.1 Parity

FastAPI parses JSON request bodies via `await request.json()` into a Python
`dict` and then runs `TypeAdapter.validate_python(...)` in **Python mode**.
Match each boundary surface to its actual parse mode:

| FastAPI Surface | Runtime Parse Mode | Naive Failure Mode | Normative Contract |
| --- | --- | --- | --- |
| **JSON Body (`Body`)** | `request.json()` -> Python mode `validate_python` | `ConfigDict(strict=True)` rejects wire JSON strings for `StrEnum`/`UUID`/`datetime` and JSON arrays for `tuple` with `422`. | `WireBodyDTO` (`strict=False, extra="forbid", validate_default=True`) + `StrictInt`/`StrictBool`, converted via `.to_domain()` into `FrozenModel` (`strict=True`, see `py-pydantic-adts`). |
| **Query / Header / Cookie** | Python mode over ASGI query/header/cookie maps | `Annotated[DTO, Depends()]` treats `tuple`/`list` fields as JSON bodies on `GET` and ignores `extra="forbid"`. | `Annotated[DTO, Query()]`, `Header()`, or `Cookie()` on `ConfigDict(frozen=True, extra="forbid", strict=False)` + bool-rejecting `int` validators. |
| **ORM Read DTO (`response_model`)** | Python mode (`getattr` at repository/adapter seam) | Combining `strict=True` and `from_attributes=True` rejects ORM `list -> tuple` and `str -> StrEnum`. | Keep `from_attributes=True` out of `domain/`; on adapter read DTOs set `from_attributes=True, strict=False` + `StrictInt`/`StrictBool`. |
| **Map Fields on DTOs** | Validation + OpenAPI 3.1 schema generation | `FrozenMap` (`MappingProxyType`) splits schemas into `-Input` and `-Output`. | Use deep-validating `PersistentMap` (`rpds.HashTrieMap`, owned by `py-pydantic-adts`) for unified OpenAPI `components.schemas`. |

```python recipe tier=2 requires=3.12
from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated, ClassVar
from uuid import UUID

from app.domain.types import FrozenModel, PersistentMap, empty_persistent_map
from fastapi import APIRouter, Cookie, Header, Query
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
)


def _reject_bool_int(value: object) -> object:
    if isinstance(value, bool):
        raise ValueError("Boolean is not a valid integer")
    return value


type SafeSlug = Annotated[
    str, Field(min_length=1, max_length=64, pattern=r"^[a-z][a-z0-9_-]*$"),
]
type PageSize = Annotated[
    int, BeforeValidator(_reject_bool_int), Field(ge=1, le=200),
]


class DeployTier(StrEnum):
    CANARY = "canary"
    PROD = "prod"


class CreateDeployCommand(FrozenModel):
    deploy_id: UUID
    service: SafeSlug
    tier: DeployTier
    replicas: Annotated[StrictInt, Field(ge=1, le=100)]
    auto_promote: StrictBool = False
    regions: tuple[SafeSlug, ...] = Field(min_length=1)


class CreateDeployWireDTO(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(
        frozen=True,
        extra="forbid",
        strict=False,
        validate_default=True,
        revalidate_instances="always",
    )

    deploy_id: UUID
    service: SafeSlug
    tier: DeployTier
    replicas: Annotated[StrictInt, Field(ge=1, le=100)]
    auto_promote: StrictBool = False
    regions: tuple[SafeSlug, ...] = Field(min_length=1)
    labels: PersistentMap[SafeSlug, str] = Field(default_factory=empty_persistent_map)

    def to_domain(self) -> CreateDeployCommand:
        return CreateDeployCommand(
            deploy_id=self.deploy_id,
            service=self.service,
            tier=self.tier,
            replicas=self.replicas,
            auto_promote=self.auto_promote,
            regions=self.regions,
        )


class DeployQueryDTO(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(
        frozen=True, extra="forbid", strict=False,
    )

    tier: DeployTier | None = None
    limit: PageSize = 50
    regions: tuple[SafeSlug, ...] = ()


class TraceHeaderDTO(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(
        frozen=True, extra="forbid", strict=False,
    )

    x_client_region: SafeSlug = "us-east"


class SessionCookieDTO(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(
        frozen=True, extra="forbid", strict=False,
    )

    ui_locale: SafeSlug = "en"


class DeployResponseDTO(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(
        frozen=True, extra="forbid", from_attributes=True, strict=False,
    )

    deploy_id: UUID
    service: SafeSlug
    tier: DeployTier
    replicas: StrictInt
    created_at: datetime
    labels: PersistentMap[SafeSlug, str] = Field(default_factory=empty_persistent_map)


router = APIRouter(prefix="/v1/deploys", tags=["deploys"])


@router.get("")
async def list_deploys(
    query: Annotated[DeployQueryDTO, Query()],
    headers: Annotated[TraceHeaderDTO, Header()],
    cookies: Annotated[SessionCookieDTO, Cookie()],
) -> dict[str, object]:
    return {
        "tier": query.tier,
        "limit": query.limit,
        "regions": list(query.regions),
        "client_region": headers.x_client_region,
        "locale": cookies.ui_locale,
    }
```

## 3. RFC 9457 ProblemDetails and Delegated 422 Redaction

Never raise `fastapi.HTTPException` inside `domain/` or `ports/`, and never
return raw `exc.errors()` from `RequestValidationError`. Delegate schema-graph
`loc` sanitization to `py-errors` (`project_validation_items` with
`allow_http_roots=True` for FastAPI `RequestValidationError`, whose `.errors()`
accepts zero keyword arguments, and `public_validation_errors` for
`pydantic.ValidationError` raised during `.to_domain()` conversion).

- **Starlette 422 constant parity:** Starlette `>= 0.48.0` provides
  `status.HTTP_422_UNPROCESSABLE_CONTENT` (replacing deprecated
  `HTTP_422_UNPROCESSABLE_ENTITY` from `< 0.48.0`). Use
  `status.HTTP_422_UNPROCESSABLE_CONTENT` on `0.48+` or integer `422` when
  supporting mixed versions.

```python recipe tier=2 requires=3.12
from __future__ import annotations

from collections.abc import Sequence
from typing import ClassVar

from app.domain.errors import (
    AppDomainError,
    project_validation_items,
    public_validation_errors,
)
from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictInt, ValidationError

PROBLEM_MEDIA_TYPE = "application/problem+json"


class ProblemDetailsDTO(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(
        frozen=True, extra="forbid", strict=True,
    )

    type: str = "about:blank"
    title: str
    status: StrictInt
    detail: str
    instance: str
    errors: tuple[dict[str, object], ...] = ()


def install_rfc9457_handlers(
    app: FastAPI,
    *,
    route_schemas: Sequence[object],
) -> None:
    @app.exception_handler(RequestValidationError)
    async def _request_validation_problem(
        request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        projected = project_validation_items(
            exc.errors(), *route_schemas, allow_http_roots=True,
        )
        payload = ProblemDetailsDTO(
            type="https://problems.example.com/validation-failed",
            title="Unprocessable Content",
            status=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="One or more request parameters failed validation",
            instance=request.url.path,
            errors=tuple(projected),
        )
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            media_type=PROBLEM_MEDIA_TYPE,
            content=payload.model_dump(mode="json"),
        )

    @app.exception_handler(ValidationError)
    async def _domain_validation_problem(
        request: Request,
        exc: ValidationError,
    ) -> JSONResponse:
        projected = public_validation_errors(exc, *route_schemas)
        payload = ProblemDetailsDTO(
            type="https://problems.example.com/validation-failed",
            title="Unprocessable Content",
            status=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Domain invariant validation failed",
            instance=request.url.path,
            errors=tuple(projected),
        )
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            media_type=PROBLEM_MEDIA_TYPE,
            content=payload.model_dump(mode="json"),
        )

    @app.exception_handler(AppDomainError)
    async def _domain_problem(
        request: Request,
        exc: AppDomainError,
    ) -> JSONResponse:
        retry_hdrs = (
            {"Retry-After": str(exc.retry_after_seconds)}
            if exc.retry_after_seconds is not None
            else {}
        )
        payload = ProblemDetailsDTO(
            type=f"https://problems.example.com/{exc.reason_code}",
            title=exc.title,
            status=exc.http_status,
            detail=exc.public_detail,
            instance=request.url.path,
        )
        return JSONResponse(
            status_code=exc.http_status,
            media_type=PROBLEM_MEDIA_TYPE,
            headers=retry_hdrs,
            content=payload.model_dump(mode="json"),
        )
```
