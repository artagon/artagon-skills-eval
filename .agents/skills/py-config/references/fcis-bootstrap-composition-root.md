# FCIS Bootstrap Composition Root (`bootstrap.py`)

## Table of Contents

- [1. Role of the Composition Root in Functional Core / Imperative Shell](#1-role-of-the-composition-root-in-functional-core--imperative-shell)
- [2. Synchronous CLI Composition Root (bootstrap_cli)](#2-synchronous-cli-composition-root-bootstrap_cli)
- [3. Asynchronous Service Composition Root (bootstrap_async)](#3-asynchronous-service-composition-root-bootstrap_async)
- [4. Anti-Patterns Retired by bootstrap.py](#4-anti-patterns-retired-by-bootstrappy)

## 1. Role of the Composition Root in Functional Core / Imperative Shell

`py-config` is the **sole owner** of the FCIS Composition Root (`src/<pkg>/bootstrap.py` or `src/<pkg>/shell/bootstrap.py`). Every application entrypoint (`py-cli` `@app.callback()`, `py-fastapi` ASGI `lifespan`, or `py-durable-jobs` worker startup) delegates dependency assembly to `bootstrap.py` so the rest of the codebase stays pure and free of ambient state:

1. **Parse frozen settings once:** Call `load_or_raise_startup_settings(...)` to validate `os.environ`, `.env`, TOML, and `/run/secrets`.
2. **Mint `SecretUnsealKey` exclusively in `bootstrap.py`:** Import `_mint_secret_unseal_key()` (`py-security`) **only** in `bootstrap.py` (enforced by `py-quality-gates` `[tool.importlinter]` forbidden contracts). Unseal `SealedSecret` credentials strictly to construct outbound adapters and register exact secret strings in `SecretVault`—**never** attach `SecretUnsealKey` to `AppContext` or pass it into `domain/`!
3. **Wire observability & resource teardown:** Configure `py-observability` stderr `structlog` + stdlib `ProcessorFormatter` with the populated `SecretVault`, construct scoped `CollectorRegistry` and `TracerProvider` instances, and register deterministic cleanup callbacks on `ExitStack` / `AsyncExitStack` (lifecycle mechanics owned by `py-concurrency`).
4. **Yield frozen slotted `AppContext`:** Return the immutable port container (`py-functional-arch`) holding structural `Protocol` ports (`FilesystemPort`, `HttpPort`, `ClockPort`, `SecretScrubberPort`).

## 2. Synchronous CLI Composition Root (`bootstrap_cli`)

Use `@contextmanager` + `contextlib.ExitStack` for CLI commands (`py-cli` stores the yielded `AppContext` on `typer.Context.obj`):

```python recipe tier=2 requires=3.12
from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


class UnsealKeyPort(Protocol): ...


class SealedValuePort(Protocol):
    def unseal(self, key: UnsealKeyPort) -> str: ...


class VaultPort(Protocol):
    def register_exact_secrets(self, values: tuple[str, ...]) -> None: ...
    def scrub(self, raw: str) -> str: ...


class ConfinedFsPort(Protocol):
    def read_regular_bytes(
        self, rel_path: str, *, max_bytes: int = 16_777_216
    ) -> bytes: ...


class TracerShutdownPort(Protocol):
    def shutdown(self) -> None: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class CliSettingsSlice:
    work_dir: Path
    log_level: str
    api_credential: SealedValuePort


@dataclass(frozen=True, slots=True, kw_only=True)
class CliAppContext:
    """Slice of AppContext (canonical type owned by py-functional-arch)."""

    fs: ConfinedFsPort
    scrubber: VaultPort
    api_auth_header: str


@contextmanager
def bootstrap_cli(
    *,
    load_settings: Callable[[], CliSettingsSlice],
    mint_unseal_key: Callable[[], UnsealKeyPort],
    make_vault: Callable[[], VaultPort],
    configure_logging: Callable[[VaultPort, str], None],
    open_confined_root: Callable[[Path], AbstractContextManager[ConfinedFsPort]],
    init_tracer: Callable[[], TracerShutdownPort],
) -> Generator[CliAppContext, None, None]:
    """Assemble and tear down CLI imperative-shell adapters deterministically."""
    settings = load_settings()
    unseal_key = mint_unseal_key()
    raw_token = settings.api_credential.unseal(unseal_key)
    del unseal_key  # Drop capability witness before yielding to command handlers

    vault = make_vault()
    vault.register_exact_secrets((raw_token,))
    configure_logging(vault, settings.log_level)

    with ExitStack() as stack:
        tracer_provider = init_tracer()
        stack.callback(tracer_provider.shutdown)
        confined_fs = stack.enter_context(open_confined_root(settings.work_dir))
        yield CliAppContext(
            fs=confined_fs,
            scrubber=vault,
            api_auth_header=f"Bearer {raw_token}",
        )
```

## 3. Asynchronous Service Composition Root (`bootstrap_async`)

For FastAPI (`py-fastapi` `lifespan`) and async workers (`py-durable-jobs`), use `@asynccontextmanager` + `AsyncExitStack` so async database pools, `httpx.AsyncClient` instances, and OpenTelemetry `TracerProvider` exporters flush and close in reverse acquisition order even if a later startup step fails (`py-concurrency` owns `AsyncExitStack.pop_all()` transfer patterns):

```python recipe tier=3 requires=3.12
from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from typing import Protocol


class AsyncPoolPort(Protocol):
    async def healthcheck(self) -> bool: ...


class AsyncHttpPort(Protocol):
    async def fetch_json(self, path: str) -> dict[str, object]: ...


class TelemetryProviderPort(Protocol):
    def shutdown(self) -> None: ...


class SealedCredPort(Protocol):
    def unseal(self, key: object) -> str: ...


class ScrubberVaultPort(Protocol):
    def register_exact_secrets(self, values: tuple[str, ...]) -> None: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class ServiceSettingsSlice:
    log_level: str
    db_dsn: SealedCredPort
    upstream_api_key: SealedCredPort


@dataclass(frozen=True, slots=True, kw_only=True)
class ServiceResources:
    db_pool: AsyncPoolPort
    http_client: AsyncHttpPort
    scrubber: ScrubberVaultPort


@asynccontextmanager
async def bootstrap_async(
    *,
    load_settings: Callable[[], ServiceSettingsSlice],
    mint_unseal_key: Callable[[], object],
    make_vault: Callable[[], ScrubberVaultPort],
    configure_logging: Callable[[ScrubberVaultPort, str], None],
    open_db_pool: Callable[[str], AbstractAsyncContextManager[AsyncPoolPort]],
    open_http_client: Callable[[str], AbstractAsyncContextManager[AsyncHttpPort]],
    init_telemetry: Callable[[], TelemetryProviderPort],
) -> AsyncGenerator[ServiceResources, None]:
    """Wire async service adapters once at startup without module singletons."""
    settings = load_settings()
    key = mint_unseal_key()
    raw_dsn = settings.db_dsn.unseal(key)
    raw_api_key = settings.upstream_api_key.unseal(key)
    del key

    vault = make_vault()
    vault.register_exact_secrets((raw_dsn, raw_api_key))
    configure_logging(vault, settings.log_level)

    async with AsyncExitStack() as stack:
        telemetry = init_telemetry()
        stack.callback(telemetry.shutdown)
        db_pool = await stack.enter_async_context(open_db_pool(raw_dsn))
        http_client = await stack.enter_async_context(open_http_client(raw_api_key))
        yield ServiceResources(db_pool=db_pool, http_client=http_client, scrubber=vault)
```

## 4. Anti-Patterns Retired by `bootstrap.py`

| Legacy Anti-Pattern | Failure Mode | `bootstrap.py` Replacement |
| --- | --- | --- |
| `@lru_cache def get_settings()` | Leaks cached env state across tests unless `cache_clear()` is called | Explicit per-run `load_settings()` inside `bootstrap_cli` / `bootstrap_async` |
| Plain `str` secret fields on `BaseSettings` | Leaks credentials in `repr(settings)` and `settings.model_dump()` | `SealedSecret` / `SecretStr` unsealed only inside `bootstrap.py` |
| Scattered `os.getenv("TIMEOUT")` in `domain/` | Breaks pure testability and bypasses prefix-typo validation | Frozen config slices injected via `AppContext` |

```python antipattern rule=cfg-no-os-environ-outside-boundary
def compute_discount(total_cents: int) -> int:
    flag = os.getenv("ENABLE_VIP_DISCOUNT", "0")  # BAD: ambient env read inside domain logic
    return total_cents if flag == "0" else int(total_cents * 0.9)
```

```python antipattern rule=cfg-no-plain-str-cred-setting
class BadSettings(BaseSettings):
    api_key: str  # BAD: plain str credential leaks in repr() and model_dump()
```
