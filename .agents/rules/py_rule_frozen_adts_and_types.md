---
trigger: glob
globs: "**/*.py, *.py"
description: "Generic Python 3.12+ rules for strict frozen Pydantic v2 ADTs, immutable collections, PEP 695 typing, zero Any, and exhaustive match dispatch."
---

# Python Rule: Frozen ADTs, Immutable Collections, and Strict Typing

Apply to all Python `3.12+` source modules.

## Module Header and Typing Discipline

- Start every module with `from __future__ import annotations`.
- Use PEP 695 `type` aliases and generic `Protocol` / class syntax (`class Repo[T: FrozenModel](Protocol):`).
- Do not add `# type: ignore` comments in production source (`src/`).
- Ban `Any`, `dict[str, Any]`, `Mapping[str, Any]`, `MutableMapping[str, Any]`, and `cast(...)` escape hatches in domain modules.

## Strict Frozen Domain Models

- Inherit every domain record and serialized envelope from a strict frozen base model (`FrozenModel` / `FrozenBase`) configured with:
  `ConfigDict(frozen=True, extra="forbid", strict=True, validate_default=True, populate_by_name=True, arbitrary_types_allowed=False)`.
- Rely on `strict=True` to reject silent coercions (`bool`-as-`int`, `str`-as-`int`, `float`-as-`int`) and `extra="forbid"` to fail closed on unknown keys.
- Never call `model_copy(update=...)` on domain models because it bypasses field and `@model_validator` hooks. Evolve immutable instances only through validated `.with_*()` methods backed by `_evolve(...)` (re-running `model_validate` under `strict=True`).

## Immutable Collections Only in `domain/`

- Use only immutable containers in `domain/` and on frozen model fields:
  - `tuple[T, ...]` for ordered sequences,
  - `frozenset[T]` for membership sets,
  - persistent hash-trie collections (`PersistentMap[K, V]` / `PersistentSet[T]` via `rpds-py`, or `MappingProxyType` on stdlib-only hot paths),
  - closed recursive `JsonValue` (`JsonScalar | tuple[JsonValue, ...] | PersistentMap[str, JsonValue]`) for arbitrary JSON payloads.
- Attach typed zero-cost default factories (such as `Field(default_factory=empty_persistent_map)`).
- Never use `list`, `dict`, `set`, `MutableMapping`, or `MutableSequence` on domain models.

## Algebraic Types, Typestates, and Exhaustive Dispatch

- Use a vetted third-party functional primitive library (such as `Expression`) for `Option[T]`, `Result[T, E]`, `Either[L, R]` (`TaggedUnion`), and `NullableOption[T]`; do not hand-roll monad combinators.
- Model closed sum types with PEP 695 `type` aliases, `Literal` discriminators, `Field(discriminator=...)`, and `@model_validator(mode="after")` cross-field invariants.
- Encode lifecycle, authorization, quarantine, and promotion invariants as distinct typestate classes so invalid transitions fail at compile time or the parse boundary.
- Wrap domain identifiers and validated primitives in `NewType` or `Annotated[..., Field(...), AfterValidator(...)]` (including capability-sealed redacted string types for sensitive diagnostics).
- Dispatch over closed sum types and enums with exhaustive `match`/`case` ending in `typing.assert_never(...)`; never write catch-all `case _:` branches on closed ADTs.
- Prefer method dot-chaining (`.map()`, `.bind()`, `.map_error()`, `.or_else_with()`) and exhaustive `match`/`case` over long unannotated `pipe(...)` chains so `mypy --strict` and `basedpyright --strict` stay in parity.
