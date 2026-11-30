# FastAPI Domain Review Lens and False-Positive Guardrails

## Contents

- [1. Four-Surface FastAPI Inspection Checklist](#1-four-surface-fastapi-inspection-checklist)
- [2. Per-Skill ast-grep Rule Severity Map](#2-per-skill-ast-grep-rule-severity-map)
- [3. Valid FastAPI Idioms Not to Flag](#3-valid-fastapi-idioms-not-to-flag)

When `py-review` Stage 4 detects FastAPI or Starlette imports in a diff, apply
this domain lens alongside `py-review`'s 4-Gate Verification Protocol (read the
full enclosing handler/lifespan, verify caller and dependency wiring across the
workspace, confirm runtime version floors in `pyproject.toml`/`uv.lock`, and
cite exact `FILE:LINE` anchors).

## 1. Four-Surface FastAPI Inspection Checklist

### Surface A — Lifespan, Dependency Scopes, and Concurrency
- **Lifespan ownership:** Flag `@app.on_event("startup"|"shutdown")`, module-time
  network/database pool creation, per-request `httpx.AsyncClient()` creation
  inside routes, and production `app.dependency_overrides` mutations (`Major`).
- **Generator dependencies:** Flag manual `get_db_session()` calls inside route
  bodies (bypasses `yield` cleanup) and `@asynccontextmanager` applied to a
  FastAPI `Depends(...)` generator (`Critical` runtime `AttributeError`).
- **Async caching & blocking calls:** Flag `@lru_cache` / `@cache` on `async def`
  (`Critical` `RuntimeError` on second await) and synchronous `time.sleep`,
  `requests.*`, or blocking `subprocess.run` inside `async def` (`Major`).

### Surface B — Request/Response DTOs and OpenAPI 3.1 Contracts
- **Body strictness trap:** Flag `ConfigDict(strict=True)` placed directly on a
  FastAPI JSON body DTO containing `UUID`, `StrEnum`, `datetime`, or `tuple`
  fields (`Major` — `request.json()` + `validate_python` rejects valid wire JSON
  with `422`; require `WireBodyDTO` -> `.to_domain()`).
- **Parameter DTO binding:** Flag `Annotated[DTO, Depends()]` or `= Depends()`
  on query/header/cookie DTOs (`Major` — require `Query()`, `Header()`, or
  `Cookie()`).
- **ORM leakage & split schemas:** Flag SQLAlchemy `DeclarativeBase` models used
  as `response_model`, `from_attributes=True` inside `domain/`, `strict=True`
  combined with `from_attributes=True`, and `FrozenMap` (`MappingProxyType`) on
  DTOs splitting OpenAPI `-Input`/`-Output` schemas (`Major`).

### Surface C — RFC 9457 Error Handling and Secret Safety
- **Raw `422` echo leaks:** Flag `RequestValidationError` handlers returning raw
  `exc.errors()` or `exc.json()`, or redefining ad-hoc `loc` walkers instead of
  calling `py-errors`'s `public_validation_errors` (`Critical` when secret or
  credential DTOs are in scope; `Major` otherwise).
- **Core boundary leaks:** Flag `fastapi.HTTPException` raised inside `domain/`
  or `ports/` modules (`Major`).

### Surface D — Middleware, Streaming, Background Work, and Auth
- **Middleware & SSE:** Flag `BaseHTTPMiddleware` subclasses (`Major` on
  streaming/SSE services; `Minor` elsewhere) and SSE generators swallowing
  `asyncio.CancelledError` (`Critical`).
- **Auth & durable work:** Flag `python-jose` imports, unpinned JWT `algorithms`,
  or missing `iss`/`aud`/`exp` validation (`Critical`), and `BackgroundTasks`
  used behind `202 Accepted` durable mutations (`Major` — route to transactional
  outbox in `py-durable-jobs`).

## 2. Per-Skill ast-grep Rule Severity Map

| Rule ID | `ast-grep` Severity | Review Verdict Tier | Required Remediation |
| --- | --- | --- | --- |
| `fastapi-no-bare-depends-dto` | `error` | `Major` | Replace empty `Depends()` with `Query()`, `Header()`, `Cookie()`, or `Depends(provider_fn)`. |
| `fastapi-no-from-attributes-in-domain` | `error` | `Major` | Remove `from_attributes=True` from `FrozenModel` domain ADTs; use `strict=False` + `StrictInt`/`StrictBool` on adapter read DTOs. |
| `fastapi-no-lru-cache-on-async` | `error` | `Critical` | Remove `@lru_cache`/`@cache` from `async def`; memoize sync pure helpers or store async resources in `lifespan` state. |
| `fastapi-no-deprecated-on-event-or-base-middleware` | `error` | `Major` | Migrate `on_event`/`add_event_handler` to `@asynccontextmanager async def lifespan`, and rewrite `BaseHTTPMiddleware` as pure ASGI middleware. |

## 3. Valid FastAPI Idioms Not to Flag

Do **not** report findings on these intentional patterns when verified in context:

1. **`async def` route without `await`:** Valid when the handler performs fast
   in-memory computation without blocking I/O (avoids threadpool dispatch hop).
2. **`def` (sync) route performing blocking I/O:** FastAPI intentionally runs
   plain `def` endpoints and sync `Depends` callables in Starlette's worker
   threadpool—only flag if it mutates thread-unsafe shared state or starves the
   default 40-thread limiter.
3. **Starlette `422` constant matching pinned lockfile:** On repos pinned to
   Starlette `< 0.48.0`, `status.HTTP_422_UNPROCESSABLE_ENTITY` is the only
   available constant; demand `HTTP_422_UNPROCESSABLE_CONTENT` only when
   Starlette `>= 0.48.0` is confirmed, or accept integer `422` anywhere.
4. **`@lru_cache(maxsize=1)` on synchronous pure helpers:** Caching an immutable
   `KeySet` parser or compiled regex table on a plain `def` is sound.
5. **`ConfigDict(frozen=True, extra="forbid", from_attributes=True, strict=False)`
   on an adapter read DTO:** Required at the persistence/HTTP read boundary so
   Python-mode attribute extraction accepts ORM sequences and enums cleanly.
6. **`httpx.ASGITransport(app=manager.app)` inside `LifespanManager(app)`:**
   Canonical async ASGI test harness on Python `3.12+`.
