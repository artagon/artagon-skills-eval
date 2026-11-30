# Discriminated ADTs, `type` Alias Traps, Builders, and Validator Hygiene

Strict-typed recipes (`pydantic>=2.12`, zero `Any`) for recursive PEP 695 discriminated
unions, callable `Discriminator`/`Tag`, polymorphic serialization traps, slotted fluent
builders, and custom-validator secret hygiene.

## Contents

- [1. Co-Located Recursive ADTs and Callable `Discriminator` + `Tag`](#1-co-located-recursive-adts-and-callable-discriminator--tag)
- [2. Three PEP 695 `type` Alias Traps and Open Inheritance Pitfalls](#2-three-pep-695-type-alias-traps-and-open-inheritance-pitfalls)
- [3. Slotted Fluent Builders Staged Before `.build()`](#3-slotted-fluent-builders-staged-before-build)
- [4. Custom Validator Secret Hygiene and Boundary Delegation](#4-custom-validator-secret-hygiene-and-boundary-delegation)

## 1. Co-Located Recursive ADTs and Callable `Discriminator` + `Tag`

Co-locate mutually recursive ADT variants in one module and reference real class symbols
inside a PEP 695 `type` alias. For external wire protocols that discriminate by key
presence rather than a flat literal field, pair `Discriminator(fn)` with `Tag(...)`, and
handle **both** raw `Mapping` payloads and already-constructed model instances inside the
selector so canonical `evolve()` and nested Python validation both succeed:

```python recipe tier=2 requires=3.12
from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Literal, assert_never, cast

from pydantic import BaseModel, ConfigDict, Discriminator, Field, StrictStr, Tag


class AdtBase(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        strict=True,
        validate_default=True,
        revalidate_instances="always",
    )


class LitExpr(AdtBase):
    kind: Literal["lit"] = "lit"
    value: int


class AddExpr(AdtBase):
    kind: Literal["add"] = "add"
    left: Expr
    right: Expr


type Expr = Annotated[LitExpr | AddExpr, Field(discriminator="kind")]


def eval_expr(expr: Expr) -> int:
    match expr:
        case LitExpr(value=v):
            return v
        case AddExpr(left=lhs, right=rhs):
            return eval_expr(lhs) + eval_expr(rhs)
    assert_never(expr)


class InlinePrompt(AdtBase):
    markdown: StrictStr = Field(min_length=1)


class FilePrompt(AdtBase):
    template_path: StrictStr = Field(min_length=1)


def _select_prompt(raw: object) -> str | None:
    if isinstance(raw, Mapping):
        keys = cast(Mapping[object, object], raw)
        if "markdown" in keys:
            return "inline"
        if "template_path" in keys:
            return "file"
    if isinstance(raw, InlinePrompt):
        return "inline"
    if isinstance(raw, FilePrompt):
        return "file"
    return None


type PromptSource = Annotated[
    Annotated[InlinePrompt, Tag("inline")] | Annotated[FilePrompt, Tag("file")],
    Discriminator(_select_prompt),
]
```

Never add a catch-all `case _:` on closed unions; see `py-type-design` for exhaustiveness
rules and `py-craft-refactor` for literal-subset splitting when an enum exceeds 8 members.

## 2. Three PEP 695 `type` Alias Traps and Open Inheritance Pitfalls

| Trap | Failure Mechanism | Mandatory Fix |
| --- | --- | --- |
| **1. String forward ref inside `type`** (`type Node = Leaf \| "Branch"`) | PEP 695 `type` bodies evaluate lazily as runtime Python expressions; `Leaf \| "Branch"` raises `TypeError` when Pydantic inspects `__value__`. | Co-locate variants in one module using real class symbols (`Leaf \| Branch`), or use `Union[Leaf, "Branch"]` + `model_rebuild(_types_namespace=...)`. |
| **2. `if TYPE_CHECKING:`-only union members** | Runtime schema generation evaluates globals; `TYPE_CHECKING`-only imports raise `PydanticUserError` / `NameError`. | Import union variants at runtime in one cycle-free `domain/` module, or pass real classes via `_types_namespace`. |
| **3. Field-only metadata inside `type` aliases** (`Field(alias="id", default="x")`) | Field-scoped keys (`alias`, `validation_alias`, `serialization_alias`, `default`, `default_factory`, `deprecated`) inside `type` aliases are rejected in Pydantic `v2.12+`. | Keep only type-level constraints (`min_length`, `pattern`, `gt`, `Strict()`, validators, `discriminator`) in `type` aliases; place `alias` and `default` on the model attribute. |
| **4. Open `BaseModel` inheritance fields (`payload: BaseEvent`)** | Pydantic serializes un-discriminated base-class fields using only the declared base schema, silently dropping subclass fields unless wrapped in `SerializeAsAny`. | Replace open base-class fields with closed discriminated unions (`Field(discriminator="kind")`); avoid `SerializeAsAny` in domain ADTs because it sacrifices closed JSON Schema contracts. |

## 3. Slotted Fluent Builders Staged Before `.build()`

When assembling complex domain specifications across multiple optional steps (test
fixtures, query plans, policy DSLs), stage intermediate fields on a trusted
`@dataclass(frozen=True, slots=True, kw_only=True)` builder using `dataclasses.replace`
and run full Pydantic validation once inside `.build()`. Notice that checking string
equality between allow/deny globs catches duplicate pattern strings only; concrete path
checks must evaluate deny patterns first via `PurePosixPath.full_match` (`3.13+`) or
confined path ports (`py-security`):

```python recipe tier=2 requires=3.13
from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import PurePosixPath
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

type GlobPattern = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=256),
]


class ScopedWriteSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    max_files: Annotated[int, Field(ge=1, le=500)] = 10
    writable_globs: tuple[GlobPattern, ...] = Field(min_length=1)
    deny_globs: tuple[GlobPattern, ...] = (".git/**", ".env", "**/*.pem")

    @model_validator(mode="after")
    def _reject_duplicate_patterns(self) -> Self:
        if set(self.writable_globs) & set(self.deny_globs):
            raise ValueError("overlapping_allow_and_deny_glob")
        return self

    def allows_relative_path(self, rel_posix_path: str) -> bool:
        candidate = PurePosixPath(rel_posix_path)
        if any(candidate.full_match(pat) for pat in self.deny_globs):
            return False
        return any(candidate.full_match(pat) for pat in self.writable_globs)


@dataclass(frozen=True, slots=True, kw_only=True)
class ScopedWriteBuilder:
    max_files: int = 10
    writable_globs: tuple[str, ...] = ()
    deny_globs: tuple[str, ...] = (".git/**", ".env", "**/*.pem")

    def allow(self, *globs: str) -> ScopedWriteBuilder:
        return replace(self, writable_globs=(*self.writable_globs, *globs))

    def limit_files(self, count: int) -> ScopedWriteBuilder:
        return replace(self, max_files=count)

    def build(self) -> ScopedWriteSpec:
        return ScopedWriteSpec(
            max_files=self.max_files,
            writable_globs=self.writable_globs,
            deny_globs=self.deny_globs,
        )
```

For filesystem confinement, symlink traversal checks, and URI/drive-prefix validation on
untrusted paths, delegate to `ConfinedRoot` and `SafeRelPath` in `py-security`.

## 4. Custom Validator Secret Hygiene and Boundary Delegation

Even `exc.json(include_url=False, include_input=False, include_context=False)` preserves
`err["msg"]` and `err["loc"]`! Interpolating raw values via f-strings inside custom
validators echoes rejected credentials directly into `err["msg"]`.

```python antipattern rule=adts-no-fstring-in-validator-raise
@field_validator("api_token", mode="after")
@classmethod
def _require_prefix(cls, val: str) -> str:
    raise ValueError(f"Invalid token prefix: {val!r}")
```

Always raise static reason codes inside custom validators, and delegate external
`ValidationError` serialization to `public_validation_errors` in `py-errors` (which walks
the declared Pydantic schema graph, preserves sequence-only `int` indices, and omits
dynamic `str`/`int` mapping keys and unknown `extra="forbid"` keys):

```python recipe tier=1 requires=3.12
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator


class CredentialsPayload(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    api_token: SecretStr = Field(min_length=32)

    @field_validator("api_token", mode="after")
    @classmethod
    def _require_prefix(cls, val: SecretStr) -> SecretStr:
        if not val.get_secret_value().startswith("tok_"):
            raise ValueError("invalid_token_prefix")
        return val
```
