---
name: py-security
description: "Hardens Python code against secrets exposure, injection, pickle/yaml loads, symlink traversal, and supply-chain risks. Use when sealing SealedSecret, SecretVault, RedactedStr [REDACTED], static_redacted_literal, argon2-cffi password hashing, secrets.token_urlsafe, SafeRelPath, ConfinedRoot O_DIRECTORY/O_NONBLOCK 0o600 fsync, subprocess killpg, LiteralString/PEP 750 SQL, packaging.licenses SPDX WITH, uv.lock sdist/wheel sha256, or PROVENANCE.json audits. Do not use for BaseSettings env loading (py-config), structlog setup (py-observability), or uv wheel builds (py-packaging-uv)."
license: Apache-2.0 AND MIT
compatibility: Requires Python 3.12+, pydantic>=2.12, packaging>=24.2, and argon2-cffi>=23.1; PEP 750 t-string SQL templates require Python 3.14+.
metadata:
  owner: artagon
  version: "3.0.0"
---

# Python Security, Sealed Witnesses & Supply-Chain Hardening

Skill marker: `artagon-python/py-security/v3`.

Enforce structural security invariants across Python `3.12+` (`3.14+` for PEP 750 templates): separate ingress secrets (`SealedSecret`) from wire-safe post-scrubber strings (`RedactedStr`), pin filesystem operations to `O_DIRECTORY | O_NOFOLLOW` descriptors, isolate subprocess groups, type SQL queries against injection, and fail closed on SPDX license and SHA-256 artifact provenance audits.

## Resource Router & Single-Owner Boundaries

| Need | Resource |
| --- | --- |
| `SealedSecret` + `SecretUnsealKey`, wire-schema-safe `RedactedStr` (`validation` & `serialization` JSON Schema), `SecretVault`, `LiteralString` SQL, and Python `3.14+` PEP 750 `Template` SQL compilation | [Sealed Values, RedactedStr & Injection Defense](references/sealed-values-and-injection.md) |
| `SafeRelPath`, `ConfinedRoot` (`O_DIRECTORY \| O_NOFOLLOW` `dir_fd`, `O_NONBLOCK` FIFO refusal, post-`os.replace` `os.fsync(dir_fd)`), isolated process-group `subprocess.run`, and `argon2-cffi` / `secrets` | [Confined I/O, Subprocesses & Cryptography](references/confined-io-and-subprocesses.md) |
| `packaging.licenses` normalization + `CC <= 6` boolean `AND`/`OR`/`WITH` SPDX evaluator, 4-step metadata audit, `uv.lock` `sdist` + `wheels` SHA-256 verifier, and `PROVENANCE.json` checks | [SPDX Expressions, Lockfile Hashes & Provenance](references/spdx-and-provenance-audit.md) |
| Dual-checker verified `SealedSecret`, `RedactedStr`, `SecretVault`, `SafeRelPath`, and `ConfinedRoot` module | [Sealed Values & ConfinedRoot Module](assets/sealed_values.py) |
| Executable per-skill `ast-grep` rule pack (`sec-*`) | [Security ast-grep Config](assets/ast-grep/sgconfig.yml) |

Sibling single-owner boundaries (plain-text skill names):
- `BaseSettings` environment/dotenv/TOML loading and `bootstrap.py` startup DI belong to `py-config`.
- `OkEnvelope[T]`, `ErrEnvelope` (consuming `RedactedStr`), and `public_validation_errors` belong to `py-errors`.
- `structlog` stderr processor pipelines and `ProcessorFormatter` bridges belong to `py-observability`.
- `uv` build, wheel packaging, and trusted publishing workflows belong to `py-packaging-uv`; HTTP JWT/session auth middleware belongs to `py-fastapi`.

## 1. Two-Type Secret Algebra (`SealedSecret` vs `RedactedStr`)

Never conflate raw credentials with scrubbed error strings:

| Property | `SealedSecret` (Ingress / Config Vault) | `RedactedStr` (Egress / Wire Witness) |
| --- | --- | --- |
| **Runtime base** | Slotted wrapper (`__slots__ = ("_raw",)`), **not** a `str` | `str` subclass (`__slots__ = ()`) with private `_REDACT_CAP` |
| **How created** | `BaseSettings` / `SealedSecret(raw)` at config ingress | `SecretVault.scrub(raw)` or `static_redacted_literal("...")` |
| **How read** | `secret.unseal(unseal_key)` (`SecretUnsealKey` from `bootstrap.py`) | Safe as `str` directly in `ErrEnvelope`, logs, and responses |
| **`repr` / `str` / JSON dump** | Always masks to `"[REDACTED]"` | Serializes scrubbed string content verbatim |
| **Pydantic JSON Schema** | `{"type": "string", "format": "password", "writeOnly": true}` | `{"type": "string", "readOnly": true}` in **both** `validation` & `serialization` modes (`Pydantic 2.12+`) while rejecting unminted runtime strings |

```python recipe tier=2 requires=3.12
from __future__ import annotations

import hmac
from dataclasses import dataclass
from typing import Final, LiteralString, Self, final, override

from pydantic import BaseModel, ConfigDict, GetCoreSchemaHandler, GetJsonSchemaHandler
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema, PydanticCustomError, core_schema

_SEAL_GUARD: Final[object] = object()
_REDACT_CAP: Final[object] = object()
REDACTED_TEXT: Final[str] = "[REDACTED]"


@final
@dataclass(frozen=True, slots=True)
class SecretUnsealKey:
    _guard: object

    def __post_init__(self) -> None:
        if self._guard is not _SEAL_GUARD:
            raise PermissionError("Mint SecretUnsealKey exclusively in bootstrap.py")


def mint_unseal_key_in_bootstrap() -> SecretUnsealKey:
    return SecretUnsealKey(_guard=_SEAL_GUARD)


def _validate_sealed(value: object) -> SealedSecret:
    if isinstance(value, SealedSecret):
        return value
    if isinstance(value, str) and value:
        return SealedSecret(value)
    raise PydanticCustomError(
        "sealed_secret_type", "Expected a non-empty secret string"
    )


def _mask_sealed(_value: SealedSecret) -> str:
    return REDACTED_TEXT


@final
class SealedSecret:
    __slots__ = ("_raw",)
    _raw: str

    def __init__(self, raw: str) -> None:
        if not raw:
            raise ValueError("SealedSecret requires a non-empty string")
        self._raw = raw

    def unseal(self, key: SecretUnsealKey) -> str:
        if getattr(key, "_guard", None) is not _SEAL_GUARD:
            raise PermissionError("Valid SecretUnsealKey required")
        return self._raw

    def constant_time_equals(self, candidate: str) -> bool:
        return hmac.compare_digest(self._raw.encode("utf-8"), candidate.encode("utf-8"))

    @override
    def __repr__(self) -> str:
        return "'[REDACTED]'"

    @override
    def __str__(self) -> str:
        return REDACTED_TEXT

    @classmethod
    def __get_pydantic_core_schema__(
        cls, _source: object, _handler: GetCoreSchemaHandler
    ) -> CoreSchema:
        return core_schema.no_info_plain_validator_function(
            _validate_sealed,
            serialization=core_schema.plain_serializer_function_ser_schema(
                _mask_sealed, return_schema=core_schema.str_schema()
            ),
        )

    @classmethod
    def __get_pydantic_json_schema__(
        cls, _cs: CoreSchema, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        schema = handler(core_schema.str_schema(min_length=1))
        schema["format"] = "password"
        schema["writeOnly"] = True
        return schema


def _validate_redacted(value: object) -> RedactedStr:
    if isinstance(value, RedactedStr):
        return value
    raise PydanticCustomError(
        "unminted_redacted_str",
        "Mint RedactedStr via SecretVault.scrub() or static_redacted_literal()",
    )


@final
class RedactedStr(str):
    __slots__ = ()

    def __new__(cls, value: str, *, _cap: object) -> Self:
        if _cap is not _REDACT_CAP:
            raise TypeError("Unminted RedactedStr construction is forbidden")
        return super().__new__(cls, value)

    @classmethod
    def __get_pydantic_core_schema__(
        cls, _source: object, _handler: GetCoreSchemaHandler
    ) -> CoreSchema:
        return core_schema.no_info_plain_validator_function(
            _validate_redacted,
            serialization=core_schema.plain_serializer_function_ser_schema(
                str, return_schema=core_schema.str_schema()
            ),
        )

    @classmethod
    def __get_pydantic_json_schema__(
        cls, _cs: CoreSchema, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        schema = handler(core_schema.str_schema())
        schema["readOnly"] = True
        return schema


def static_redacted_literal(message: LiteralString) -> RedactedStr:
    return RedactedStr(message, _cap=_REDACT_CAP)


class PublicDiagnostic(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    reason_code: str
    detail: RedactedStr
```

## 2. Defense-in-Depth Hardening Checklist

1. **Descriptor-pinned filesystem confinement (`ConfinedRoot`):** Validate relative paths (`SafeRelPath`), open the trusted root with `O_RDONLY | O_CLOEXEC | O_DIRECTORY | O_NOFOLLOW`, walk subdirectories via `dir_fd`, refuse FIFOs/sockets via `O_NONBLOCK` + `stat.S_ISREG` + `max_bytes`, stage writes in `.leaf.<hex>.tmp` (`0o600`), `os.fsync(tmp_fd)`, `os.replace(..., src_dir_fd=dir_fd, dst_dir_fd=dir_fd)`, and `os.fsync(dir_fd)` afterwards.
2. **Parameterized SQL (`LiteralString` & PEP 750 `Template`):** Require `query: LiteralString` on Python `3.12+` DB ports with bound parameters, or compile PEP 750 `t"SELECT ... WHERE id = {user_id}"` `Template` objects on Python `3.14+` into `($1, params)` tuples.
3. **Subprocess group isolation:** Enforce `shell=False`, explicit `"--"` option terminators, minimal `env=` allowlists, `stdin` credential delivery, `start_new_session=True`, and `os.killpg(proc.pid, signal.SIGKILL)` on timeout.
4. **Static & dependency security gates:** Run `ruff check --select S` (or `bandit`) alongside `uv run pip-audit --require-hashes --disable-pip`, plus 4-step SPDX boolean license evaluation, `uv.lock` `sdist` + `wheels` SHA-256 checks, and `PROVENANCE.json` digest verification (`hmac.compare_digest`).

## 3. `ast-grep` Structural Rules (`sec-*`)

Run `ast-grep scan --config plugins/artagon-python/skills/py-security/assets/ast-grep/sgconfig.yml` to enforce all four security rules:
- `sec-no-unsafe-exec-or-deser`: Blocks `eval`, `exec`, `pickle`/`marshal`/`shelve` loads, `yaml.load` (`unsafe_load`/`FullLoader`/`UnsafeLoader`), and `shell=True`.
- `sec-no-interpolated-sql`: Blocks f-strings, `.format()`, and `%` interpolation inside `.execute()` / `.executemany()` / `sqlalchemy.text()`.
- `sec-redacted-literal-const-only`: Blocks f-strings, calls, and runtime variables inside `static_redacted_literal(...)`.
- `sec-no-insecure-temp-or-weak-hash`: Blocks `tempfile.mktemp`, `md5`/`sha1` without `usedforsecurity=False`, `random.*` token generation, and `ssl._create_unverified_context`.

```python antipattern rule=sec-no-interpolated-sql
# BAD: f-string SQL interpolation enables tautology and stacked-query injection
cursor.execute(f"SELECT id, email FROM accounts WHERE email = '{user_email}'")
```

## Harmless invocation

Example: `py-security audit src/my_pkg/`.

Scan Python files read-only with `assets/ast-grep/sgconfig.yml` and inspect secret wrappers, `dir_fd` path confinement, subprocess invocations, SQL parameterization, and `uv.lock` / `PROVENANCE.json` integrity without modifying files or printing secret values. Report `mutations=none`.

## Output contract

Return these items:
- Secret boundary design (`SealedSecret` + `SecretUnsealKey` at ingress, `SecretVault` / `RedactedStr` at egress, `hmac.compare_digest` comparisons).
- Confinement and injection controls (`ConfinedRoot` `dir_fd` + post-`os.replace` `os.fsync`, `LiteralString` or `3.14` PEP 750 `Template` SQL, isolated `subprocess.run`).
- Supply-chain & license audit status (`packaging.licenses` boolean SPDX verdict, `uv.lock` `sdist` + `wheels` SHA-256 verification, `PROVENANCE.json` check).
- Verification results (`ast-grep`, `ruff --select S`, `radon cc -n C`, `mypy --strict`, `basedpyright`, JSON Schema `validation` + `serialization` round-trip).
