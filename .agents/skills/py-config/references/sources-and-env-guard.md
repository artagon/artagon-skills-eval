# Custom Sources & Low-CC Environment Prefix Guard

## Table of Contents

- [1. Deterministic 5-Source Precedence & Hardened Secrets Mount](#1-deterministic-5-source-precedence--hardened-secrets-mount)
- [2. Wiring the Low-CC Schema Environment Prefix Guard](#2-wiring-the-low-cc-schema-environment-prefix-guard)
- [3. Secret-Safe Startup Boundary Loader (SettingsStartupError)](#3-secret-safe-startup-boundary-loader-settingsstartuperror)
- [4. Pytest Suite: Typos, Nested Keys, Aliases & Non-Leakage](#4-pytest-suite-typos-nested-keys-aliases--non-leakage)

## 1. Deterministic 5-Source Precedence & Hardened Secrets Mount

Declare explicit source precedence in `settings_customise_sources` so test constructor overrides win first, followed by process `os.environ`, optional local `.env`, checked-in non-secret TOML defaults, and hardened container secret mounts (`/run/secrets`):

1. **Skip absent `/run/secrets` cleanly:** Guard `file_secret_settings` behind `secrets_path.is_dir()` to prevent `UserWarning: directory "/run/secrets" does not exist` in local dev and CI.
2. **Verify mount hygiene before reading:** Reject symlinked secret mount roots and world-writable (`0o002`) secret files so misconfigured volume mounts fail closed at startup:

```python recipe tier=2 requires=3.12
from __future__ import annotations

import os
import stat
from pathlib import Path

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, SecretStr
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)

_MAX_SECRET_FILE_BYTES = 65_536


def _verify_secrets_mount(secrets_dir: Path) -> bool:
    try:
        dir_st = os.lstat(secrets_dir)
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(dir_st.st_mode) or not stat.S_ISDIR(dir_st.st_mode):
        raise PermissionError(f"Secrets mount must be a real directory: {secrets_dir}")
    for entry in secrets_dir.iterdir():
        st = os.lstat(entry)
        if stat.S_ISREG(st.st_mode):
            if st.st_mode & stat.S_IWOTH:
                raise PermissionError(
                    f"World-writable secret file refused: {entry.name}"
                )
            if st.st_size > _MAX_SECRET_FILE_BYTES:
                raise ValueError(
                    f"Secret file exceeds {_MAX_SECRET_FILE_BYTES}B: {entry.name}"
                )
    return True


class RedisSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    url: str = "redis://localhost:6379/0"
    max_connections: int = Field(default=20, ge=1, le=500)


class ServiceSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SVC_",
        env_nested_delimiter="__",
        case_sensitive=False,
        env_ignore_empty=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
        toml_file="configs/defaults.toml",
        secrets_dir="/run/secrets",
    )

    redis: RedisSettings = Field(default_factory=RedisSettings)
    auth_credential: SecretStr = Field(
        min_length=24,
        validation_alias=AliasChoices("auth_credential", "SVC_LEGACY_CREDENTIAL"),
    )
    request_timeout_s: float = Field(default=10.0, gt=0.0, le=300.0)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        sources: list[PydanticBaseSettingsSource] = [
            init_settings,
            env_settings,
            dotenv_settings,
        ]
        toml_file = Path(str(cls.model_config.get("toml_file") or ""))
        if toml_file.is_file():
            sources.append(TomlConfigSettingsSource(settings_cls, toml_file=toml_file))
        secrets_dir = Path(str(cls.model_config.get("secrets_dir") or ""))
        if secrets_dir.name and _verify_secrets_mount(secrets_dir):
            sources.append(file_secret_settings)
        return tuple(sources)
```

```python antipattern rule=cfg-settings-require-frozen-forbid
class MutableSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SVC_")  # BAD: missing frozen=True & extra="forbid"
```

## 2. Wiring the Low-CC Schema Environment Prefix Guard

`pydantic-settings` filters `os.environ` to recognized field names before Pydantic's `extra="forbid"` runs, so typos like `APP_DB_POORT=5433` silently fall back to defaults. Import `validate_prefixed_environ` from `assets/env_prefix_guard.py` (decomposed into pure helpers with **Radon `CC <= 6`** each) so your settings model validates:

1. **Unprefixed `validation_alias` by default:** Unless `env_prefix_target` is `"alias"` or `"all"`, `validation_alias` (`str`, `AliasChoices`, and `AliasPath` head) is matched **without** `env_prefix`.
2. **`populate_by_name` / `validate_by_name` gate:** `f"{env_prefix}{field_name}"` is accepted alongside `validation_alias` only when `populate_by_name=True` or `validate_by_name=True`.
3. **Nested `BaseModel`, parent JSON, and dynamic `FrozenMap` keys:** Accepts `APP_DB='{...}'`, `APP_DB__HOST`, and `APP_LABELS__TIER` while rejecting `APP_DB_POORT` and reporting **variable names only** (never secret values):

```python recipe tier=2 requires=3.12
from __future__ import annotations

import os
from collections.abc import Mapping
from types import MappingProxyType
from typing import Annotated, ClassVar, Self

from pydantic import (
    AfterValidator,
    AliasChoices,
    AliasPath,
    BaseModel,
    ConfigDict,
    Field,
    PlainSerializer,
    SecretStr,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict


class EnvGuardPort:
    """Import validate_prefixed_environ from assets/env_prefix_guard.py."""

    @staticmethod
    def check(
        cls: type[BaseModel], env: Mapping[str, str], ignored: frozenset[str]
    ) -> None:
        del cls, env, ignored


def _freeze_labels(raw: Mapping[str, str]) -> Mapping[str, str]:
    return MappingProxyType(dict(raw))


def _empty_labels() -> Mapping[str, str]:
    return MappingProxyType({})


FrozenLabels = Annotated[
    Mapping[str, str],
    AfterValidator(_freeze_labels),
    PlainSerializer(dict, return_type=dict[str, str]),
]


class DbGroup(BaseModel):
    model_config = ConfigDict(
        frozen=True, extra="forbid", populate_by_name=True, hide_input_in_errors=True
    )
    host: str = "localhost"
    port: int = Field(
        default=5432,
        ge=1,
        le=65535,
        validation_alias=AliasChoices("port", AliasPath("endpoint", "port")),
    )


class StrictPrefixedSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="APP_",
        env_nested_delimiter="__",
        case_sensitive=False,
        env_ignore_empty=True,
        populate_by_name=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    IGNORED_ENV_KEYS: ClassVar[frozenset[str]] = frozenset({"APP_BUILD_SHA"})

    db: DbGroup = Field(default_factory=DbGroup)
    labels: FrozenLabels = Field(default_factory=_empty_labels)
    signing_secret: SecretStr = Field(
        min_length=16,
        validation_alias=AliasChoices(
            "LEGACY_SIGNING_SECRET",
            AliasPath("APP_AUTH_BUNDLE", "signing_secret"),
        ),
    )

    @model_validator(mode="after")
    def _reject_unknown_prefixed_os_env(self) -> Self:
        # Call validate_prefixed_environ(type(self), os.environ, ignored_keys=...):
        EnvGuardPort.check(type(self), os.environ, self.IGNORED_ENV_KEYS)
        return self
```

## 3. Secret-Safe Startup Boundary Loader (`SettingsStartupError`)

Do **not** write ad-hoc flat `KNOWN_SETTINGS_FIELDS` filters (which drop sequence indices and break when nested submodels are added). Delegate safe `ValidationError` location projection to `py-errors`'s canonical `public_validation_errors(exc, StrictPrefixedSettings)` schema-walker, write structured JSON to `sys.stderr`, and suppress chained tracebacks with `from None`:

```python recipe tier=2 requires=3.12
from __future__ import annotations

import json
import sys
from collections.abc import Callable, Sequence
from typing import TextIO

from pydantic import BaseModel, ValidationError

type SafeErrorProjector = Callable[
    [ValidationError, type[BaseModel]], Sequence[dict[str, object]]
]


class SettingsStartupError(RuntimeError):
    """Static startup error suppressing raw ValidationError tracebacks."""


def load_or_raise_startup_settings[S: BaseModel](
    settings_cls: type[S],
    project_errors: SafeErrorProjector,
) -> S:
    try:
        return settings_cls.model_validate({})
    except ValidationError as exc:
        safe_items = list(project_errors(exc, settings_cls))
        err_stream: TextIO = sys.stderr
        payload = {"errors": safe_items, "event": "settings_validation_failed"}
        _ = err_stream.write(json.dumps(payload, sort_keys=True) + "\n")
        err_stream.flush()
        raise SettingsStartupError(
            "Invalid startup configuration; see stderr log"
        ) from None
```

## 4. `pytest` Suite: Typos, Nested Keys, Aliases & Non-Leakage

Test valid nested delimiters (`APP_DB__ENDPOINT__PORT`), dynamic `FrozenMap` keys (`APP_LABELS__TIER`), unprefixed `validation_alias`, `env_ignore_empty=True`, unknown `APP_DB_POORT` rejection, and `SettingsStartupError from None` secret non-leakage:

```python recipe tier=2 requires=3.12
from __future__ import annotations

import traceback
from collections.abc import Callable

import pytest
from pydantic import BaseModel


def verify_startup_non_leakage(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    loader: Callable[[], BaseModel],
    startup_err_cls: type[Exception],
) -> None:
    canary = "short-EXAMPLE"
    monkeypatch.setenv("APP_SIGNING_SECRET", canary)
    monkeypatch.setenv("APP_DB_POORT", canary)

    with pytest.raises(startup_err_cls) as exc_info:
        _ = loader()

    assert exc_info.value.__cause__ is None
    assert exc_info.value.__suppress_context__ is True
    tb_text = "".join(traceback.format_exception(exc_info.value))
    err_out = capsys.readouterr().err
    assert canary not in tb_text
    assert canary not in err_out
```
