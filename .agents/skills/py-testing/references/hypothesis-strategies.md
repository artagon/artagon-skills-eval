# Compositional Hypothesis Strategies, Shrinking & Differential Oracles

## 1. Profile Registration Honoring CLI Overrides

Register standard `dev`, `ci`, and `thorough` profiles in `tests/conftest.py` with `deadline=None` on every profile (numeric deadlines flake on loaded CI runners; caught by `test-hypothesis-soundness`). Check `config.getoption("--hypothesis-profile", default=None)` inside `pytest_configure` before calling `settings.load_profile(...)` so explicit CLI `--hypothesis-profile=thorough` flags are never overwritten (see canonical implementation in `assets/testing_contracts.py`):

| Profile | `max_examples` | `derandomize` | `deadline` | Trigger |
| --- | ---: | --- | --- | --- |
| `dev` | `50` | `False` | `None` | Default local iteration |
| `ci` | `100` | `True` | `None` | `CI=1` (deterministic replay) |
| `thorough` | `1000` | `False` | `None` | `HYPOTHESIS_PROFILE=thorough` or `--hypothesis-profile=thorough` |

Anti-pattern caught by `test-hypothesis-soundness`:

```python antipattern rule=test-hypothesis-soundness
settings.register_profile("ci", max_examples=100, deadline=200)
```

## 2. Strategy Hierarchy: `register_type_strategy` -> `builds` -> `@st.composite`

Choose the narrowest compositional strategy constructor:

1. **`st.register_type_strategy(NewType, strategy)`:** Register constrained nominal scalar `NewType` values once (e.g., `TenantId`, `KebabSlug`, `SafeRelPath`). Once registered, `st.builds(LeafRecord)` and `st.from_type(TenantId)` generate valid values automatically.
2. **`st.builds(Model, ...)`:** Use for simple product types with independent fields and zero cross-field `@model_validator` constraints.
3. **`@st.composite`:** Mandatory for Pydantic v2 models with `@model_validator(mode="after")` cross-field invariants, discriminated sum types, and `FrozenMap` / `PersistentMap` fields.
4. **`st.recursive(..., max_leaves=8)`:** Mandatory for recursive JSON trees and nested AST/policy ADTs to prevent unbounded memory blowups and keep shrinking fast.

```python recipe tier=2 requires=3.12
from __future__ import annotations

from typing import NewType

from hypothesis import strategies as st
from pydantic import BaseModel, ConfigDict, Field, model_validator

TenantId = NewType("TenantId", str)
_TENANT_ST = st.from_regex(r"^[a-z][a-z0-9-]{2,15}$", fullmatch=True).map(TenantId)
st.register_type_strategy(TenantId, _TENANT_ST)


class DateWindow(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    tenant_id: TenantId
    start_day: int = Field(ge=1, le=365)
    end_day: int = Field(ge=1, le=365)

    @model_validator(mode="after")
    def _ordered(self) -> DateWindow:
        if self.end_day < self.start_day:
            raise ValueError("end_day must be >= start_day")
        return self


@st.composite
def valid_date_window(draw: st.DrawFn) -> DateWindow:
    tenant = draw(_TENANT_ST)
    start = draw(st.integers(min_value=1, max_value=365))
    end = draw(st.integers(min_value=start, max_value=365))
    return DateWindow(tenant_id=tenant, start_day=start, end_day=end)
```

## 3. Shrinking Discipline & `HealthCheck` Hygiene

- **Construct, do not filter:** Draw `end = draw(st.integers(min_value=start, max_value=365))` instead of drawing `end` independently and calling `assume(end >= start)`. Heavy `assume()` triggers `HealthCheck.filter_too_much` and ruins shrinking.
- **Order `st.one_of` simplest-first:** Put scalar and flat variants before recursive or nested variants (`st.one_of(leaf_st, branch_st)`) so Hypothesis shrinks complex trees directly toward base cases.
- **Pin regressions with `@example(...)`:** Whenever Hypothesis finds a minimal counterexample, lock it permanently above `@given(...)` with `@example(...)` so deterministic CI executes it on every run.
- **Keep fixtures pure:** Never silence `HealthCheck.function_scoped_fixture` around stateful fixtures; generate pure inputs via `@st.composite` and create fresh per-example directories with `tempfile.TemporaryDirectory()` inside the test body when filesystem assertions run per example.

## 4. Paired Positive (`valid_*`) & Adversarial (`invalid_*`) Strategies

Always pair a positive generator (proving construction, round-trip, and normalization) with an adversarial rejection generator proving fail-closed `ValidationError` on control bytes (`\x00`–`\x1f`, `\x7f`), path traversal (`..`, leading `/`), fullwidth Unicode homoglyphs, and `bool`-as-`int` inputs under `strict=True`:

```python recipe tier=2 requires=3.12
from __future__ import annotations

import pytest
from hypothesis import example, given
from hypothesis import strategies as st
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator


class SafeSlug(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    value: str = Field(min_length=1, max_length=32, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    priority: int = Field(ge=1, le=10)

    @field_validator("value")
    @classmethod
    def _reject_control_chars(cls, val: str) -> str:
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in val):
            raise ValueError("control characters forbidden")
        return val


@st.composite
def valid_slug_payload(draw: st.DrawFn) -> dict[str, object]:
    slug = draw(st.from_regex(r"^[a-z0-9]{1,8}(?:-[a-z0-9]{1,8}){0,2}$", fullmatch=True))
    prio = draw(st.integers(min_value=1, max_value=10))
    return {"value": slug, "priority": prio}


@st.composite
def invalid_slug_payload(draw: st.DrawFn) -> dict[str, object]:
    bad_case = draw(
        st.one_of(
            st.just({"value": "../escape", "priority": 1}),
            st.just({"value": "ok\x00nul", "priority": 1}),
            st.just({"value": "\uff41\uff42", "priority": 1}),
            st.just({"value": "valid-slug", "priority": True}),
            st.integers(min_value=11, max_value=100).map(lambda n: {"value": "ok", "priority": n}),
        )
    )
    return bad_case


@given(payload=valid_slug_payload())
def test_slug_round_trip(payload: dict[str, object]) -> None:
    model = SafeSlug.model_validate(payload)
    assert SafeSlug.model_validate_json(model.model_dump_json()) == model


@example(payload={"value": "valid-slug", "priority": True})
@given(payload=invalid_slug_payload())
def test_slug_rejects_adversarial_inputs(payload: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        SafeSlug.model_validate(payload)
```

## 5. Four Property Families & Differential Refactoring Oracles

Select properties matching the domain operation:

| Property Family | Invariant Asserted | Best Target |
| --- | --- | --- |
| **Round-trip** | `decode(encode(x)) == x` | Pydantic ADTs, wire codecs, TOML/JSON serializers |
| **Idempotency** | `f(f(x)) == f(x)` | Normalizers, scrubbers, deduplicators, formatters |
| **Metamorphic** | Monotonicity, permutation invariance, scaling laws | Pricing, scoring, ranking, quota calculators |
| **Differential oracle** | `new_pure_fn(x) == legacy_reference(x)` | FCIS extractions (`py-craft-refactor`), algorithmic rewrites |

Canonical **Differential Refactoring Oracle** (sole owner in `py-testing`; cited by `py-craft-refactor` during multi-module FCIS extractions):

```python recipe tier=2 requires=3.12
from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st


def legacy_tiered_fee(cents: int) -> int:
    if cents <= 1000:
        return (cents * 5) // 100
    return 50 + ((cents - 1000) * 3) // 100


def pure_tiered_fee(cents: int) -> int:
    base_slice = min(cents, 1000)
    excess_slice = max(cents - 1000, 0)
    return (base_slice * 5) // 100 + (excess_slice * 3) // 100


@given(cents=st.integers(min_value=0, max_value=500_000))
def test_pure_extraction_matches_legacy_oracle(cents: int) -> None:
    assert pure_tiered_fee(cents) == legacy_tiered_fee(cents)
```
