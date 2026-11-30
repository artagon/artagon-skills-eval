---
name: py-config
description: "Loads frozen Python 12-factor pydantic-settings BaseSettings configuration and wires FCIS bootstrap.py startup. Use when configuring SettingsConfigDict, get_settings() factory DI, monkeypatch.setenv overrides, env_ignore_empty, NoDecode, dotenv, TOML, /run/secrets, environ typo guards, SettingsStartupError, or AppContext wiring. Do not use for domain ADTs (py-pydantic-adts), pure FCIS port design (py-functional-arch), or secret vaults (py-security)."
license: Apache-2.0 AND MIT
compatibility: Requires Python 3.12+, pydantic>=2.12, and pydantic-settings>=2.7.
metadata:
  owner: artagon
  version: "3.0.0"
---

# Python 12-Factor Configuration & FCIS Bootstrap Root

Skill marker: `artagon-python/py-config/v3`.

Parse environment variables, gitignored `.env` files, TOML defaults, and container secret mounts once at startup into deeply frozen `BaseSettings` objects, and wire runtime adapters inside one explicit Composition Root (`bootstrap.py`)—never via import-time singletons, `@lru_cache` globals, or scattered `os.environ` reads.

## Resource Router & Sibling Single-Owner Boundaries

| Need | Resource |
| --- | --- |
| 5-source `settings_customise_sources`, hardened `/run/secrets` checks, refactored `CC <= 6` schema env-prefix guard, `SettingsStartupError from None`, and `pytest` recipes | [Custom Sources & Low-CC Environment Prefix Guard](references/sources-and-env-guard.md) |
| Sync `bootstrap_cli` and async `bootstrap_async` Composition Root wiring `SecretUnsealKey`, `SecretVault`, `structlog`, telemetry, and adapters into `AppContext` | [FCIS Bootstrap Composition Root](references/fcis-bootstrap-composition-root.md) |
| Complete dual-checker verified `CC <= 6` schema environment prefix guard | [Schema Env Prefix Guard Module](assets/env_prefix_guard.py) |
| Executable per-skill `ast-grep` rule pack (`cfg-*`) | [Config ast-grep Config](assets/ast-grep/sgconfig.yml) |

Sibling single-owner boundaries (plain-text skill names):
- Non-settings frozen ADTs, `FrozenMap`, and `PersistentMap` belong to `py-pydantic-adts`.
- `AppContext` port-container type design and pure FCIS layer rules belong to `py-functional-arch`.
- `SealedSecret`, `SecretUnsealKey`, `RedactedStr`, and `SecretVault` belong to `py-security`.
- `public_validation_errors` schema-walking `ValidationError` projection belongs to `py-errors`.
- `ExitStack` and `AsyncExitStack` resource mechanics belong to `py-concurrency`; stderr `structlog` pipelines belong to `py-observability`.

## 1. Frozen `BaseSettings` (`pydantic>=2.12`, `FrozenMap`, `env_ignore_empty`)

Configure every `BaseSettings` model with `SettingsConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True, env_ignore_empty=True)`:

- **`env_ignore_empty=True`:** Prevents empty CI/Kubernetes variables such as `APP_PORT=""` from failing integer parsing instead of falling back to declared defaults.
- **Immutable collections (`FrozenMap` / `tuple`):** Never place mutable `dict` or `list` fields on frozen settings. Use `FrozenMap[str, str]` (or `PersistentMap` from `py-pydantic-adts`) and `Annotated[tuple[str, ...], NoDecode, BeforeValidator(...)]` for comma-separated env strings.
- **Credential sealing:** Wrap every password, signing key, token, or DSN credential in `SecretStr` (Tier 1) or `SealedSecret` (`py-security`, Tier 2/3)—never plain `str`.

```python recipe tier=2 requires=3.12
from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType
from typing import Annotated, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    SecretStr,
    model_validator,
)
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Environment(StrEnum):
    LOCAL = "local"
    STAGING = "staging"
    PRODUCTION = "production"


def _parse_csv_tuple(raw: object) -> object:
    if isinstance(raw, str):
        return tuple(part.strip() for part in raw.split(",") if part.strip())
    return raw


def _freeze_str_map(raw: Mapping[str, str]) -> Mapping[str, str]:
    return MappingProxyType(dict(raw))


def _empty_str_map() -> Mapping[str, str]:
    return MappingProxyType({})


CsvTuple = Annotated[tuple[str, ...], NoDecode, BeforeValidator(_parse_csv_tuple)]
FrozenStrMap = Annotated[
    Mapping[str, str],
    AfterValidator(_freeze_str_map),
    PlainSerializer(dict, return_type=dict[str, str]),
]


class DatabaseConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    host: str = "localhost"
    port: int = Field(default=5432, ge=1, le=65535)
    name: str = "app"
    password: SecretStr


class AppSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="APP_",
        env_nested_delimiter="__",
        case_sensitive=False,
        env_ignore_empty=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    environment: Environment = Environment.LOCAL
    db: DatabaseConfig
    signing_secret: SecretStr = Field(min_length=32)
    cors_origins: CsvTuple = ()
    labels: FrozenStrMap = Field(default_factory=_empty_str_map)

    @model_validator(mode="after")
    def _enforce_production_db_host(self) -> Self:
        if self.environment is Environment.PRODUCTION and self.db.host == "localhost":
            raise ValueError("APP_DB__HOST must not be 'localhost' in production")
        return self


def load_settings_from_sources() -> AppSettings:
    """Explicit startup factory called from bootstrap.py (no @lru_cache globals)."""
    return AppSettings.model_validate({})
```

## 2. Ban Import-Time `Settings()`, `@lru_cache` Globals & Raw `ValidationError`

1. **Zero import-time instantiation:** Executing `settings = AppSettings()` at module top level or inside parameter defaults crashes `pytest` collection and `--help` whenever production credentials are unset, and adds `~90 ms` eager import latency.
2. **Zero `@lru_cache` singletons:** Process-global cached settings leak across tests unless manually cleared. Construct `AppSettings` once inside `bootstrap.py` and pass immutable slices into adapters and `AppContext`.
3. **Secret-safe startup boundary:** Note that `hide_input_in_errors=True` does not eliminate `"input"` keys or unsafe `msg` text from raw `ValidationError.errors()`. Project safe locations via `py-errors`'s `public_validation_errors(exc, AppSettings)` onto `stderr` and `raise SettingsStartupError("Invalid startup configuration; see stderr log") from None`.

## 3. Schema-Driven `os.environ` Prefix Typo Guard (Landmine #6)

`SettingsConfigDict(extra="forbid")` rejects unknown init kwargs and `.env` keys, yet `pydantic-settings` **silently ignores misspelled OS environment variables** (`APP_DB_POORT=5433`). Wire `validate_prefixed_environ(cls, os.environ)` from `assets/env_prefix_guard.py` (`Radon CC <= 6` across every helper) inside `@model_validator(mode="after")` so nested `APP_DB__PORT`, parent JSON `APP_DB`, dynamic `FrozenMap` keys (`APP_LABELS__TIER`), and unprefixed `validation_alias` / `AliasChoices` / `AliasPath` keys pass while unknown `APP_*` names fail closed without echoing secret values.

## 4. `ast-grep` Structural Rules (`cfg-*`)

Run `ast-grep scan --config plugins/artagon-python/skills/py-config/assets/ast-grep/sgconfig.yml` to gate all four configuration invariants:
- `cfg-no-os-environ-outside-boundary`: Forbids `os.environ`, `os.getenv`, and `load_dotenv` outside `config.py`, `settings.py`, `bootstrap.py`, and `shims/`.
- `cfg-settings-require-frozen-forbid`: Requires both `frozen=True` and `extra="forbid"` on every `SettingsConfigDict(...)`.
- `cfg-no-plain-str-cred-setting`: Rejects plain `str` / `str | None` credential fields on `BaseSettings` subclasses.
- `cfg-no-import-time-settings`: Rejects top-level and default-argument `*Settings()` instantiation.

```python antipattern rule=cfg-no-import-time-settings
GLOBAL_SETTINGS = AppSettings()  # BAD: executes env parsing at module import time
```

## Harmless invocation

Example: `py-config inspect src/my_pkg/config.py and src/my_pkg/bootstrap.py`.

Scan target modules read-only with `assets/ast-grep/sgconfig.yml` and check for import-time `*Settings()` calls, `@lru_cache` globals, mutable `dict` fields, plain `str` credentials, missing `env_ignore_empty=True`, or unguarded `env_prefix` typos. Report `mutations=none`.

## Output contract

Return these items:
- Frozen `BaseSettings` and nested `BaseModel` schemas (`frozen=True`, `extra="forbid"`, `hide_input_in_errors=True`, `env_ignore_empty=True`, `FrozenMap`/`PersistentMap`, `SealedSecret`/`SecretStr`).
- 5-source precedence order (`settings_customise_sources`), `CC <= 6` prefix typo guard coverage, and `SettingsStartupError from None` boundary loader.
- Composition Root (`bootstrap.py`) wiring `AppContext` without global singletons.
- Verification results (`pytest` `monkeypatch` isolation & non-leak canary checks, `ast-grep`, `ruff`, `radon cc -n C`, `mypy --strict`, `basedpyright`).
