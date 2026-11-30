# Sealed Values, RedactedStr & Injection Defense

## Table of Contents

- [1. Trust Boundary: `SealedSecret`, `SecretUnsealKey` & `RedactedStr`](#1-trust-boundary-sealedsecret-secretunsealkey--redactedstr)
- [2. `SecretVault` Exact + Pattern Scrubber (`SYN-L-05` Safe)](#2-secretvault-exact--pattern-scrubber-syn-l-05-safe)
- [3. `LiteralString` & Identifier Allowlists (`Python 3.12+`)](#3-literalstring--identifier-allowlists-python-312)
- [4. PEP 750 `Template` (`t"..."`) SQL Compiler (`Python 3.14+`)](#4-pep-750-template-t-sql-compiler-python-314)
- [5. Structural Antipatterns (`sec-no-interpolated-sql`, `sec-redacted-literal-const-only`)](#5-structural-antipatterns-sec-no-interpolated-sql-sec-redacted-literal-const-only)

## 1. Trust Boundary: `SealedSecret`, `SecretUnsealKey` & `RedactedStr`

Keep raw credentials and scrubbed diagnostic text in **disjoint types** (canonical module in `assets/sealed_values.py`):

1. **`SealedSecret` + `SecretUnsealKey` (Ingress Vault):**
   - `SealedSecret` does **not** inherit from `str`, so passing it to `json.dumps`, string formatting, or URL builders fails static type checking and runtime `isinstance(..., str)` checks.
   - `__repr__`, `__str__`, `__format__`, and Pydantic serialization unconditionally emit `"[REDACTED]"`, and `__getstate__`, `__reduce__`, and `__reduce_ex__` raise `TypeError` so raw secrets never leak into `pickle`, `jsonpickle`, `multiprocessing`, or `InterpreterPoolExecutor` pipes.
   - `SecretUnsealKey` is minted once in `bootstrap.py` (`py-config`) and passed only to outbound adapter constructors (DB pool, HTTP client). **Trust-model note:** `SecretUnsealKey` is a cooperative Functional-Core / Imperative-Shell architecture guard that blocks accidental domain/logging unsealing; it is not a sandbox against hostile native extensions inside the same Python process (`gc.get_referents` / `object.__getattribute__`).
2. **Wire-Schema-Safe `RedactedStr` (`SYN-M-05`):**
   - `RedactedStr` subclasses `str` (`__slots__ = ()`), rejects direct `RedactedStr("raw")` calls unless `_cap is _REDACT_CAP`, and implements `__copy__`, `__deepcopy__`, and `__reduce__` so `model_copy(deep=True)` and worker pickling preserve witness invariants safely.
   - Pairing `core_schema.no_info_plain_validator_function(_validate_redacted_instance, serialization=...)` with `__get_pydantic_json_schema__` delegating to `handler(core_schema.str_schema())` lets `TypeAdapter(PublicErrorDoc).json_schema(mode="validation")` **and** `mode="serialization"` emit `{"type": "string", "readOnly": true}` on Pydantic `2.12+`, while `PublicErrorDoc.model_validate({"detail": "unscrubbed"})` fails closed with `ValidationError`.
   - **ValidationError leak caveat:** `ConfigDict(hide_input_in_errors=True)` hides `"input"` on built-in validators, yet custom `@field_validator` `ValueError(f"bad {v}")` messages still surface in `exc.errors()[i]["msg"]`. Never echo inputs in validator exceptions, and project errors via `py-errors` `public_validation_errors` + `RedactedStr`.

## 2. `SecretVault` Exact + Pattern Scrubber (`SYN-L-05` Safe)

Register exact runtime credential strings (sorted longest-first so prefix secrets never leave suffix tails exposed) plus structural bearer and PEM/OpenSSH/PGP private-key patterns, minting `RedactedStr` witnesses (`scrub()` is defense-in-depth; always register runtime secrets in `exact_secrets` rather than relying on regex heuristics alone). Construct PEM regex literals via string concatenation (`"-----BEGIN " + r"(?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----"`) so static secret scanners never false-positive on scrubber source files:

```python recipe tier=2 requires=3.12
from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from typing import Final, LiteralString, Self, final, override

from pydantic import (
    BaseModel,
    ConfigDict,
    GetCoreSchemaHandler,
    GetJsonSchemaHandler,
    TypeAdapter,
)
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema, PydanticCustomError, core_schema

_REDACT_CAP: Final[object] = object()
REDACTED_TEXT: Final[str] = "[REDACTED]"
_AUTH_HEADER_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:Bearer|Basic)\s+\S+", re.IGNORECASE
)
_PEM_BLOCK_RE: Final[re.Pattern[str]] = re.compile(
    "-----BEGIN " + r"(?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----"
)


def _validate_redacted_instance(value: object) -> RedactedStr:
    if isinstance(value, RedactedStr):
        return value
    raise PydanticCustomError(
        "unminted_redacted_str",
        "RedactedStr is output-only; mint via SecretVault or static_redacted_literal",
    )


def _unpickle_redacted_str(raw: str) -> RedactedStr:
    return SecretVault().scrub(raw)


@final
class RedactedStr(str):
    __slots__ = ()

    def __new__(cls, value: str, *, _cap: object) -> Self:
        if _cap is not _REDACT_CAP:
            raise TypeError(
                "Mint RedactedStr via SecretVault.scrub() or static_redacted_literal()"
            )
        return super().__new__(cls, value)

    def __copy__(self) -> Self:
        return self

    def __deepcopy__(self, _memo: object) -> Self:
        return self

    @override
    def __reduce__(self) -> tuple[Callable[[str], RedactedStr], tuple[str]]:
        return (_unpickle_redacted_str, (str(self),))

    @classmethod
    def __get_pydantic_core_schema__(
        cls, _source: object, _handler: GetCoreSchemaHandler
    ) -> CoreSchema:
        return core_schema.no_info_plain_validator_function(
            _validate_redacted_instance,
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


@final
class SecretVault:
    __slots__ = ("_exact_values", "_min_len")

    def __init__(self, exact_secrets: Iterable[str] = (), *, min_len: int = 6) -> None:
        self._min_len: int = min_len
        cleaned = {s for s in exact_secrets if len(s) >= min_len and s != REDACTED_TEXT}
        self._exact_values: tuple[str, ...] = tuple(
            sorted(cleaned, key=len, reverse=True)
        )

    def scrub(self, raw: str) -> RedactedStr:
        out = raw
        for secret_val in self._exact_values:
            if secret_val in out:
                out = out.replace(secret_val, REDACTED_TEXT)
        if _PEM_BLOCK_RE.search(out):
            out = REDACTED_TEXT
        elif _AUTH_HEADER_RE.search(out):
            out = _AUTH_HEADER_RE.sub(REDACTED_TEXT, out)
        return RedactedStr(out, _cap=_REDACT_CAP)


class WireErrorPreview(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    code: str
    detail: RedactedStr


def export_both_wire_schemas() -> tuple[dict[str, object], dict[str, object]]:
    adapter = TypeAdapter(WireErrorPreview)
    return adapter.json_schema(mode="validation"), adapter.json_schema(
        mode="serialization"
    )
```

## 3. `LiteralString` & Identifier Allowlists (`Python 3.12+`)

Type every SQL execution port with `query: LiteralString` (`PEP 675`) so `mypy --strict` and `basedpyright` reject runtime f-strings and concatenated user input at compile time. When dynamic column ordering is required, map user sort keys through an explicit `MappingProxyType` allowlist of `LiteralString` fragments—never interpolate raw column names:

```python recipe tier=2 requires=3.12
from __future__ import annotations

from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Final, LiteralString, Protocol

SORT_CLAUSE_ALLOWLIST: Final[Mapping[str, LiteralString]] = MappingProxyType(
    {
        "created_desc": "ORDER BY created_at DESC",
        "email_asc": "ORDER BY email ASC",
    }
)


class SafeSqlCursorPort(Protocol):
    def execute_query(
        self,
        sql: LiteralString,
        params: Sequence[object] = (),
    ) -> list[dict[str, object]]: ...


def list_tenant_accounts(
    cursor: SafeSqlCursorPort,
    *,
    tenant_id: str,
    sort_key: str = "created_desc",
    limit: int = 50,
) -> list[dict[str, object]]:
    order_clause = SORT_CLAUSE_ALLOWLIST.get(sort_key)
    if order_clause is None:
        raise ValueError(f"Unsupported sort_key: {sort_key}")
    capped_limit = max(1, min(limit, 200))
    statement: LiteralString = (
        f"SELECT id, email, created_at FROM accounts "
        f"WHERE tenant_id = %s {order_clause} LIMIT %s"
    )
    return cursor.execute_query(statement, (tenant_id, capped_limit))
```

## 4. PEP 750 `Template` (`t"..."`) SQL Compiler (`Python 3.14+`)

On Python `3.14+`, PEP 750 template literals (`t"SELECT ... WHERE id = {account_id}"`) produce a `string.templatelib.Template` rather than an eagerly concatenated `str`, separating static `strings` from runtime `Interpolation` objects:

- Reject any `Interpolation` carrying a `conversion` (`!r`, `!s`, `!a`), which would coerce values before binding.
- Permit `format_spec == "ident"` only for allowlisted SQL identifiers matching `^[A-Za-z_][A-Za-z0-9_]*$`, quoting them as `"identifier"`.
- Bind `format_spec == ""` values to positional `$1, $2, ...` placeholders and reject unknown format specs:

```python recipe tier=2 requires=3.14
from __future__ import annotations

import re
from dataclasses import dataclass
from string.templatelib import Interpolation, Template
from typing import Final

_IDENT_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass(frozen=True, slots=True)
class CompiledSqlQuery:
    sql: str
    params: tuple[object, ...]


def _quote_sql_ident(raw_ident: object, allowed_identifiers: frozenset[str]) -> str:
    if not isinstance(raw_ident, str) or raw_ident not in allowed_identifiers:
        raise ValueError("SQL :ident must be an allowlisted str identifier")
    if not _IDENT_RE.match(raw_ident):
        raise ValueError("Invalid SQL identifier syntax")
    return f'"{raw_ident}"'


def _compile_interpolation(
    part: Interpolation,
    params: list[object],
    allowed_identifiers: frozenset[str],
) -> str:
    if part.conversion is not None:
        raise ValueError(f"Conversions (!{part.conversion}) forbidden in SQL templates")
    if part.format_spec == "ident":
        return _quote_sql_ident(part.value, allowed_identifiers)
    if part.format_spec != "":
        raise ValueError(f"Unsupported SQL template format_spec: {part.format_spec!r}")
    params.append(part.value)
    return f"${len(params)}"


def compile_pg_template(
    query: Template,
    *,
    allowed_identifiers: frozenset[str] = frozenset(),
) -> CompiledSqlQuery:
    if not isinstance(query, Template):
        raise TypeError("Expected a Python 3.14+ PEP 750 Template (t'...')")
    fragments: list[str] = []
    params: list[object] = []
    for item in query:
        if isinstance(item, str):
            fragments.append(item)
        else:
            fragments.append(_compile_interpolation(item, params, allowed_identifiers))
    return CompiledSqlQuery(sql="".join(fragments), params=tuple(params))


def build_lookup_query(table_name: str, tenant_id: str) -> CompiledSqlQuery:
    allowed = frozenset({"accounts", "audit_events"})
    return compile_pg_template(
        t"SELECT id, created_at FROM {table_name:ident} WHERE tenant_id = {tenant_id}",
        allowed_identifiers=allowed,
    )
```

## 5. Structural Antipatterns (`sec-no-interpolated-sql`, `sec-redacted-literal-const-only`)

```python antipattern rule=sec-no-interpolated-sql
# BAD: string formatting inside execute() bypasses driver parameterization
cursor.execute("SELECT * FROM invoices WHERE invoice_no = '%s'" % user_invoice_no)
```

```python antipattern rule=sec-redacted-literal-const-only
# BAD: passing an f-string or runtime exception text bypasses SecretVault scrubbing
leaked = static_redacted_literal(f"Upstream call failed with {raw_upstream_body}")
```
