---
name: py-pydantic-adts
description: "Models immutable read-only Python Pydantic v2 frozen domain ADTs, FrozenModel, FrozenBase, PersistentMap, PersistentSet, and JSON Schemas. Use when parsing untrusted JSON or YAML payloads into validated BaseModel records, FrozenMap, evolve() updates, WrapValidator, ValidationInfo, field_validator, model_validator, StringConstraints, StrictInt booleans, finite JsonValue, discriminated unions, TypeAdapter, or slotted builders. Do not use for static typing (py-type-design), FastAPI routes (py-fastapi), BaseSettings (py-config), or profiling (py-performance)."
license: "Apache-2.0 AND MIT"
compatibility: "Requires Python 3.12+ (3.14 supported) and pydantic>=2.12 (Tier 1). Tier 2 persistent containers require rpds-py; Draft 2020-12 schema checks use jsonschema."
metadata:
  owner: artagon
  version: "3.0.0"
---

# Python Pydantic v2 Algebraic Data Types

Skill marker: `artagon-python/py-pydantic-adts/v3`.

Parse untrusted JSON, YAML, TOML, CLI, and wire payloads once at the system edge into
closed, deeply immutable Pydantic `v2` (`pydantic>=2.12`) sum and product types so
illegal states are unrepresentable. Reserve `BaseModel` for untrusted parse boundaries,
cross-field invariants, and Draft 2020-12 JSON Schema contracts; use
`@dataclass(frozen=True, slots=True, kw_only=True)` for trusted internal envelopes and
fluent builders.

## Reference & Asset Router

Load only the reference matching the active modeling task:

| Need | Resource |
| --- | --- |
| `FrozenBase`/`FrozenModel` (`@dataclass_transform`), `FrozenMap` vs deep-validating `PersistentMap`/`PersistentSet`, finite `JsonValue`, `evolve()` | [immutability and collections](references/immutability-and-collections.md) |
| `Before`/`After`/`Wrap`/`PlainValidator`, `ValidationInfo.mode`/`context`, `PlainSerializer`/`WrapSerializer`, `FailFast`, `StringConstraints`, cached `Final` `TypeAdapter`, Draft 2020-12 JSON Schema | [validators, serializers, and schemas](references/validators-serializers-schemas.md) |
| PEP 695 discriminated unions, callable `Discriminator`/`Tag`, 3 `type` alias traps, slotted fluent builders, custom-validator secret hygiene | [discriminated ADTs and builders](references/discriminated-adts-builders.md) |
| Complete dual-checker (`mypy --strict` + `basedpyright`) reference module | [pydantic_adts_core.py](assets/pydantic_adts_core.py) |
| Per-skill Python `ast-grep` rule pack (`6` `adts-*` rules) | [ast-grep config](assets/ast-grep/sgconfig.yml) |

Route adjacent concerns to their sole owner in plain text:
- PEP 695 `Protocol` variance, `TypeIs`, `LiteralString`, `TypeForm`, phantom states, and `assert_never`: `py-type-design`.
- FastAPI `0.115+` route wiring, `WireDTO` seams, `Annotated[..., Query()]`, and OpenAPI 3.1: `py-fastapi`.
- `pydantic-settings` v2 `.env` / TOML loading and `bootstrap.py` Composition Root: `py-config`.
- Construct latency/footprint benchmark tables (`TypedDict` vs `@dataclass` vs `BaseModel`) and `3.13t`/`3.14t` scaling: `py-performance`.
- Canonical `public_validation_errors` schema-walker, `Ok`/`Err`, and `OkEnvelope`/`ErrEnvelope`: `py-errors`.
- `SealedSecret`, `RedactedStr`, `ConfinedRoot`, and `SafeRelPath` confinement: `py-security`.
- `[tool.*]` `pyproject.toml` configuration (including `[tool.pydantic-mypy]`): `py-quality-gates`.

## 1. Four-Tier Selection & Five Anti-Fit Rules

Select the lightest construct that enforces the boundary contract (see `py-performance`
for measured construct latency and byte footprint tables):

| Tier | Runtime Dependencies | Record & Collection Contract |
| --- | --- | --- |
| **Tier 0: Stdlib Hot Path** | Stdlib only | `@dataclass(frozen=True, slots=True, kw_only=True)`, `tuple`, `frozenset`, `MappingProxyType`, explicit `not isinstance(v, bool)` guards |
| **Tier 1: Baseline** | `pydantic>=2.12` | `FrozenBase` (`strict=False, extra="forbid", validate_default=True, revalidate_instances="always"`), `tuple`, `frozenset`, `FrozenMap`, `StrictBool`/`StrictInt` |
| **Tier 2: Strict Functional Core** | Tier 1 + `rpds-py` | `FrozenModel` (`strict=True`, `@dataclass_transform`), deep-validating `PersistentMap`/`PersistentSet`, finite `JsonValue`, `NewType` + `Annotated` |
| **Tier 3: Hexagonal Workspace** | Tier 1 or Tier 2 + gates | Domain ADTs isolated in `domain/` with `adts-*` `ast-grep` rules and `import-linter` (`py-quality-gates`) |

Never use frozen Pydantic `BaseModel` for these five anti-fit workloads:
1. **Tight numerical or inner loops:** Use `numpy`, `polars`, or slotted `@dataclass`.
2. **SQLAlchemy 2.0 `DeclarativeBase` ORM entities:** Confine mutable ORM rows to `shell/persistence/` (`py-persistence`) and map to frozen domain models at the repository seam.
3. **Gigabyte streaming / ETL loops:** Use `polars`, `pyarrow`, or streaming generators (`py-performance`).
4. **Stateful runtime handles (`AsyncSession`, `httpx.AsyncClient`, locks, sockets):** Inject via PEP 695 `Protocol` ports on slotted `AppContext` (`py-functional-arch`); never set `arbitrary_types_allowed=True` on domain models.
5. **Trusted post-boundary envelopes and fluent builders:** Use `@dataclass(frozen=True, slots=True, kw_only=True)`.

## 2. `FrozenBase` vs `FrozenModel`, Strictness Asymmetry & `evolve()`

- **JSON-vs-Python strictness asymmetry:** Direct `Model.model_validate_json(raw, strict=True)` parses in JSON mode, accepting JSON arrays/strings for `tuple`, `frozenset`, `StrEnum`, `UUID`, and `datetime`. By contrast, `Model.model_validate(py_dict, strict=True)` (after `yaml.safe_load`, `tomllib.loads`, `json.loads`, ORM rows, or FastAPI body dicts) runs in Python mode and rejects `list -> tuple` and `str -> StrEnum`.
  - Use **Tier-1 `FrozenBase` (`strict=False`)** + selective `StrictBool`/`StrictInt` on YAML/TOML/ORM/HTTP wire DTOs, or bridge `list -> tuple` selectively via `WrapValidator` inspecting `ValidationInfo.mode == "python"`.
  - Use **Tier-2 `FrozenModel` (`strict=True` + `@dataclass_transform(kw_only_default=True, frozen_default=True, field_specifiers=(Field, PrivateAttr))`)** on JSON edges and typed domain cores so positional args and mutations fail statically even without a mypy plugin.
- **Attribute-extracted `evolve()`:** Never call `model.model_copy(update=...)` (skips all validators and `extra="forbid"`) or `self.model_dump(mode="python")` (emits `@computed_field` keys, thaws containers, drifts on aliases). Extract `{k: getattr(self, k) for k in type(self).model_fields}`, resolve canonical/alias keys unambiguously, pass `by_alias=False, by_name=True`, and restore `self.model_fields_set | set(resolved)`.

```python antipattern rule=adts-no-model-copy-update
updated = policy.model_copy(update={"floor": 0.9})
```

```python antipattern rule=adts-no-dump-based-evolve
def evolve(self, **updates: object):
    return type(self).model_validate({**self.model_dump(mode="python"), **updates})
```

## 3. Deep-Validating `PersistentMap` / `PersistentSet` & Finite `JsonValue`

Never declare mutable `list`, `dict`, or `set` fields on domain models, and never enable
`arbitrary_types_allowed=True` for bare `MappingProxyType` (crashes JSON Schema).

- **Tier-1 `FrozenMap[K, V]`:** Zero extra dependencies via `MappingProxyType` + `BeforeValidator`/`AfterValidator(deep_freeze)` + `PlainSerializer(deep_thaw)`. Limited to small read-only Tier-1 models (unhashable, unpicklable, serialization schema degrades to `additionalProperties: true`).
- **Tier-2 `PersistentMap[K, V]` & `PersistentSet[T]` (`rpds-py`):**
  - Keep **separate** adapters (`_PersistentMapPydantic` and `_PersistentSetPydantic`) with an `if TYPE_CHECKING:` split exposing `HashTrieMap[K, V]` / `HashTrieSet[T]` statically (preserving `.insert()`, `.remove()`, `.discard()`) and `Mapping[K, V]` / `AbstractSet[T]` at runtime for `get_args()`.
  - **Mandatory deep element validation:** Never short-circuit `HashTrieMap` / `HashTrieSet` with `core_schema.is_instance_schema(...)` ahead of typed `dict_schema` / `set_schema`! Unwrap mappings/sets via `before` coercion so preconstructed native containers with invalid keys or elements fail identically on Python and JSON ingress (see [immutability and collections](references/immutability-and-collections.md)).
  - **Finite `JsonValue`:** Reject `inf`/`-inf`/`nan` using `Annotated[StrictFloat, Field(allow_inf_nan=False)]` with `None` placed last (`RUF036`).

## 4. Validators, Discriminated Unions, Cached `TypeAdapter` & Rules

- **4-Layer Validator Order:** (1) `BeforeValidator` / `WrapValidator` (accepting `object`, reading `ValidationInfo.mode`/`context`), (2) Rust core `Field(...)` / `StringConstraints` / `FailFast()` (place `FailFast()` *before* `WrapValidator` in `Annotated[...]`), (3) `AfterValidator` single-field invariants, (4) `@model_validator(mode="after")` cross-field invariants (pure, zero I/O).
- **Module-cached `Final` `TypeAdapter`:** Bind `POLICY_ADAPTER: Final[TypeAdapter[SelectionPolicy]] = TypeAdapter(SelectionPolicy)` once at module scope — never instantiate `TypeAdapter(...)` inside hot loops or handlers (`py-performance`).
- **Custom validator secret hygiene:** Raise static reason strings (`raise ValueError("invalid_token_prefix")`) inside validators — never interpolate raw values into f-strings (`err["msg"]` survives `exc.json(include_input=False)`). Delegate `ValidationError` projection to `public_validation_errors` in `py-errors`.

```python recipe tier=2 requires=3.12
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Annotated, Final, Literal, assert_never

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator


class DomainBase(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        strict=True,
        validate_default=True,
        revalidate_instances="always",
    )


class LexPolicy(DomainBase):
    kind: Literal["lex"] = "lex"
    objectives: tuple[str, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique(self) -> LexPolicy:
        if len(set(self.objectives)) != len(self.objectives):
            raise ValueError("duplicate_objectives")
        return self


class FloorPolicy(DomainBase):
    kind: Literal["floor"] = "floor"
    minimum: Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)]


type Policy = Annotated[LexPolicy | FloorPolicy, Field(discriminator="kind")]
POLICY_ADAPTER: Final[TypeAdapter[Policy]] = TypeAdapter(Policy)


def describe(policy: Policy) -> str:
    match policy:
        case LexPolicy(objectives=objs):
            return f"lex:{','.join(objs)}"
        case FloorPolicy(minimum=val):
            return f"floor:{val:.2f}"
    assert_never(policy)


@dataclass(frozen=True, slots=True, kw_only=True)
class FloorBuilder:
    minimum: float = 0.5

    def with_minimum(self, value: float) -> FloorBuilder:
        return replace(self, minimum=value)

    def build(self) -> FloorPolicy:
        return FloorPolicy(minimum=self.minimum)
```

### Enforced `ast-grep` Rules (`6` Rules)

Run `ast-grep scan --config assets/ast-grep/sgconfig.yml src/` to enforce:
`adts-no-model-copy-update`, `adts-no-dump-based-evolve`, `adts-no-model-construct`,
`adts-no-mutable-domain-collections` (`**/domain/**`),
`adts-no-open-or-arbitrary-config` (`**/domain/**`), and
`adts-no-fstring-in-validator-raise`.

## Harmless invocation

Example: `py-pydantic-adts audit domain models in src/my_pkg/domain/`.

Inspect target `.py` files read-only against the six `adts-*` rules, strictness
boundaries, deep-validation container bridges, and cached `TypeAdapter` contracts
without editing files. Report `mutations=none`.

## Output contract

Return these items when authoring or auditing Pydantic v2 ADTs:
- Selected tier (`Tier 0`–`Tier 3`) with boundary rationale (`FrozenBase` vs `FrozenModel`, `FrozenMap` vs `PersistentMap`/`PersistentSet`).
- Created or audited models, container adapters, builders, cached `TypeAdapter`s, and schema exports with exact paths.
- Verification results (`ruff`, `radon cc -n C`, `mypy --strict`, `basedpyright`, `ast-grep`, Draft 2020-12 `jsonschema` parity, and Python-vs-JSON deep validation tests), labeling any unrun check `not checked`.
