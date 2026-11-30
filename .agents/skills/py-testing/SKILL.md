---
name: py-testing
description: "Authors Python pytest suites, fixtures, fakes, Hypothesis property and stateful tests, contracts, branch coverage, and mutmut mutation testing. Use when writing --fail-on-skip plugins, @st.composite strategies, RuleBasedStateMachine, Mock or AsyncMock specs, fixture leaks, parametrize, test_*.py or conftest.py checks, jsonschema Draft 2020-12 parity, @pytest.mark.typing, BrPart coverage, assertion rigor, or async tests. Do not use for pyproject.toml gate config or hooks (py-quality-gates), PR diff reviews (py-review), or production refactoring (py-craft-refactor)."
license: 'Apache-2.0 AND MIT'
compatibility: 'Requires Python 3.12+ (3.13t/3.14t optional for free-threaded contention tests). Dev tools: pytest>=9.0, pytest-cov>=6.0, hypothesis>=6.150, jsonschema>=4.23, mutmut>=3.3.0, mypy>=2.2, basedpyright>=1.39.'
metadata:
  owner: artagon
  version: "3.0.0"
---

# Python Testing, Property Verification & Mutation Suites

Skill marker: `artagon-python/py-testing/v3`.

Author deterministic, strict-typed Python `3.12+` test suites using `pytest`, compositional Hypothesis property and stateful testing, structural `Protocol` fakes with shared Port Contract Suites, Draft 2020-12 schema and dual-checker typing contracts, branch coverage, and `mutmut>=3.3.0` mutation verification.

## Reference Router

Load only the reference matching the testing task:

| Need | Reference |
| --- | --- |
| Typed `Generator[T, None, None]` fixtures, tuple `parametrize`, structural fakes, Port Contract Suites, async cancellation/`Event`/`Barrier`/backpressure, `3.13t`/`3.14t` contention | [Fixtures, Fakes, and Async Concurrency](references/fixtures-fakes-and-async.md) |
| Hypothesis `dev`/`ci`/`thorough` profiles, `st.register_type_strategy`, `st.builds`, `@st.composite`, shrinking, `valid_*`/`invalid_*` pairs, differential refactoring oracles | [Hypothesis Strategies and Oracles](references/hypothesis-strategies.md) |
| Advanced `RuleBasedStateMachine` (`@initialize`, `@precondition`, `consumes`, `asyncio.Runner`) and `SecretVault` canary redaction & clip-boundary PBT | [Stateful Model Checking and Canary PBT](references/stateful-and-canary-pbt.md) |
| Hardened `StashKey` `_FailOnSkipPlugin`, Draft 2020-12 validation+serialization schemas, goldens, `assert_type`, batched dual-checker `@pytest.mark.typing`, `pytest-cov`, `mutmut>=3.3.0` | [Contracts, Typing, Coverage, and Mutation](references/contracts-typing-and-mutation.md) |
| 5-gate PR review lens for `tests/` and `conftest.py` diffs (loaded by `py-review` Stage 4) | [Test Diff Review Lens](references/test-review-lens.md) |

Reusable canonical assets bundled in this skill:

- Type-checked `conftest.py` plugin, Hypothesis profile registration, and `FakeClock` contract module: [testing_contracts.py](assets/testing_contracts.py).
- Live-tested `ast-grep` rule pack (`7` `test-*` rules scoped strictly to test files): [ast-grep config](assets/ast-grep/sgconfig.yml).

Plain-text sibling boundaries:

- Canonical `[tool.pytest.ini_options]`, `[tool.coverage.*]`, and `[tool.mutmut]` TOML tables: `py-quality-gates`.
- `CliRunner()` Click `8.2+` CLI integration patterns (`stdout`/`stderr` split, `NO_COLOR`): `py-cli`.
- `SecretVault`, `RedactedStr`, and `PROVENANCE.json` definitions: `py-security`.
- Effect `Protocol` port design and structural fake interfaces: `py-functional-arch`.
- Free-threaded `3.13t`/`3.14t` architecture and profiling: `py-performance`.

## 1. Non-Negotiable Test Execution Contract

Always run `pytest` with `--import-mode=importlib --fail-on-skip` and bytecode disabled so missing dependencies, collection skips, or teardown skips never mask regressions:

```bash
PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 \
  uv run --locked pytest -p pytest_cov -p hypothesispytest \
  --import-mode=importlib --fail-on-skip -q
```

Core invariants enforced across every test module:

1. **Zero silent skips:** Ban `@pytest.mark.skip`, `pytest.skip(...)`, and `pytest.importorskip(...)` (`test-no-unconditional-skip`). Track known upstream defects exclusively with `@pytest.mark.xfail(reason="Issue #...", strict=True)`.
2. **Session-isolated plugin state:** Store `--fail-on-skip` skip lists in `pytest.StashKey[list[str]]`, never module-level mutable lists (`test-no-mutable-shared-state-or-raw-environ`). Exclude `hasattr(report, "wasxfail")` on **both** `pytest_collectreport` and `pytest_runtest_logreport` and preserve `ExitCode.INTERRUPTED`, `INTERNAL_ERROR`, and `USAGE_ERROR`.
3. **Typed `yield` teardown:** Annotate every `yield` fixture as `-> Generator[T, None, None]` (3-arg form for Python `3.12` compatibility) and wrap `yield` inside `try / finally` so teardown runs on test failure.
4. **Fakes before mocks:** Verify pure domain logic with plain values and Hypothesis; verify shell adapters with non-inheriting structural `Protocol` fakes plus a shared **Port Contract Suite**. When mocking third-party libraries is unavoidable, require `spec_set=` or `autospec=True` and never patch private `_attributes` (`test-no-unspecced-mock-or-private-patch`).
5. **Deterministic time and concurrency:** Ban wall-clock `time.sleep()` and unguarded non-zero `asyncio.sleep()` (`test-no-wall-clock-sleep`). Inject `FakeClock`, coordinate tasks with `asyncio.Event` / `asyncio.Barrier`, and assert bounded queue backpressure under `asyncio.timeout`.
6. **Hypothesis soundness:** Register `dev` (`50`), `ci` (`100`, `derandomize=True`), and `thorough` (`1000`) profiles all with `deadline=None`, honoring CLI `--hypothesis-profile` (`test-hypothesis-soundness`). Register constrained scalar strategies via `st.register_type_strategy` and build cross-field Pydantic v2 ADTs with `@st.composite` (`test-hypothesis-from-type-advisory`).
7. **Exact assertions and mutation floors:** Ban tautological asserts (`assert True`, `assert x == x`), argument-blind `.assert_called()`, and unanchored `pytest.raises(Exception)` (`test-no-weak-assert-or-loose-raises`). Target `>= 85%` package branch coverage (`>= 90%` in `domain/`) and `>= 85%` `mutmut>=3.3.0` domain mutant kill rate.

## 2. Minimal Canonical Unit & Property Template

Every test verifies one observable contract with exact domain assertions, tuple `parametrize` names (Ruff `PT006`), and constructive Hypothesis strategies:

```python recipe tier=2 requires=3.12
from __future__ import annotations

import pytest
from hypothesis import example, given
from hypothesis import strategies as st
from pydantic import BaseModel, ConfigDict, Field


class Discount(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    percent: int = Field(ge=0, le=50)


def apply_discount(cents: int, discount: Discount) -> int:
    if cents < 0:
        raise ValueError("cents must be non-negative")
    return cents - (cents * discount.percent) // 100


@st.composite
def valid_discount(draw: st.DrawFn) -> Discount:
    return Discount(percent=draw(st.integers(min_value=0, max_value=50)))


@pytest.mark.parametrize(
    ("cents", "percent", "expected"),
    [
        pytest.param(100, 0, 100, id="zero-discount"),
        pytest.param(100, 50, 50, id="max-discount"),
    ],
)
def test_apply_discount_boundaries(cents: int, percent: int, expected: int) -> None:
    assert apply_discount(cents, Discount(percent=percent)) == expected


def test_apply_discount_rejects_negative_cents() -> None:
    with pytest.raises(ValueError, match="non-negative"):
        apply_discount(-1, Discount(percent=10))


@example(cents=1, discount=Discount(percent=50))
@given(cents=st.integers(min_value=0, max_value=1_000_000), discount=valid_discount())
def test_apply_discount_monotonic_bounds(cents: int, discount: Discount) -> None:
    discounted = apply_discount(cents, discount)
    assert 0 <= discounted <= cents
```

## 3. Anti-Patterns Caught Mechanically (`ast-grep`)

Run the skill rule pack directly on any test suite:

```bash
ast-grep scan --config skills/py-testing/assets/ast-grep/sgconfig.yml tests/
```

| Rule ID | Severity | Mechanical Check |
| --- | --- | --- |
| `test-no-unconditional-skip` | `error` | Bans `@pytest.mark.skip`, `pytest.skip`, `pytest.importorskip` |
| `test-no-unspecced-mock-or-private-patch` | `warning` | Requires `spec_set=`/`autospec=True`; bans patching private `_attrs` |
| `test-no-wall-clock-sleep` | `error` | Bans `time.sleep` and unguarded non-zero `asyncio`/`anyio.sleep` |
| `test-no-weak-assert-or-loose-raises` | `error` | Bans `assert True`, `assert x == x`, `.assert_called()`, broad `raises` without `match=`, non-strict `xfail` |
| `test-no-mutable-shared-state-or-raw-environ` | `error` | Bans mutable test globals, mutable shared fixtures, direct `os.environ` writes, Click `mix_stderr=` |
| `test-hypothesis-soundness` | `error` | Bans numeric or non-`None` `deadline=` in `@settings(...)` and `settings.register_profile(...)` |
| `test-hypothesis-from-type-advisory` | `warning` | Advises against `st.from_type(T)` without a matching `register_type_strategy(T, ...)` for `T` |

## Harmless invocation

Example: `py-testing audit tests/ in tools/my_pkg/ without modifying files`.

Run `ast-grep scan --config skills/py-testing/assets/ast-grep/sgconfig.yml tests/` and inspect `conftest.py` and `tests/` read-only for missing `--fail-on-skip`, `wasxfail` gaps, wall-clock sleeps, unspecced mocks, mutable shared fixtures, numeric Hypothesis deadlines, or weak assertions, and report findings without mutating files. Report `mutations=none`.

## Output contract

Return these verifiable items:

- Test files, `conftest.py` plugins, strategy modules, or contract suites created or updated.
- Exact `pytest --import-mode=importlib --fail-on-skip`, Hypothesis profile, dual-checker typing (`mypy` + `basedpyright`), coverage (`--cov-branch`), or `mutmut` command outputs (or `not checked` if unexecuted).
- Verification that zero skips, zero wall-clock sleeps, and zero `test-*` `ast-grep` errors remain.
- Residual testing gaps explicitly noted (e.g., untested free-threaded `3.14t` lane or unexecuted mutation run).
