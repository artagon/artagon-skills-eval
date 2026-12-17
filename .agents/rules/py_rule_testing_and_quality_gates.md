---
trigger: glob
globs: "**/*.py, *.py"
description: "Generic Python rules for Hypothesis property-based testing defaults, required property categories, and mandatory static/structural quality gates."
---

# Python Rule: Property-Based Testing and Static Quality Gates

Apply whenever writing, refactoring, or verifying Python modules and test suites.

## Property-Based Testing (Hypothesis) as Default

- Default to Hypothesis property-based tests (`@pytest.mark.property`) for all pure domain functions, algebraic primitives (`Option`, `Result`, `Either`, `NullableOption`), parsers and validators, confinement/redaction boundaries, and frozen model evolution (`_evolve()` / `.with_*()`).
- Prefer properties over hand-picked single examples whenever an invariant holds over a domain; reserve example tests for regression pins and imperative I/O wiring.
- Configure deterministic Hypothesis profiles (`deadline=None`, selectable via `HYPOTHESIS_PROFILE=dev|ci|thorough`):
  - `dev`: `50` examples (fast local iteration).
  - `ci`: `100` examples, `derandomize=True` (deterministic CI).
  - `thorough`: `1000` examples (pre-release and stress runs).
- Cover four required property categories for new modules:
  1. **Algebraic / monad laws:** Functor identity and composition, monad left/right identity and associativity, `Either` tag/match symmetry, and error-channel mapping.
  2. **Parse / serialize round-trip laws:** Deterministic JSON and wire round-trips without falsy/`NOTHING` confusion across options, persistent collections, and structured records.
  3. **Immutability & strict-rejection laws:** `_evolve()` never mutates the original instance; `strict=True` rejects silent coercions (`bool`-as-`int`, etc.); `extra="forbid"` rejects unknown keys.
  4. **Security, confinement & redaction invariants:** Non-leakage and idempotence of secret scrubbing, capability-token enforcement, and path-traversal/symlink confinement rejection.
- Add negative compile-time typing tests (`tests/typing/`) to verify illegal states fail static type checking.

## Mandatory Mechanical Quality Gates

Run and pass all configured project gates before handoff:

- **Lint & format (`ruff`):** Enforce strict rule sets (`E, F, I, B, UP, SIM, RUF, C90, PT, RET, ARG, BLE, TRY, T20, S`), `max-complexity = 8`, and clean `ruff format --check`.
- **Complexity (`radon`):** Zero Grade-C or worse functions (`CC > 10`) via `radon cc -n C`.
- **Dual static type checkers:** Both `mypy --strict` (with `pydantic.mypy`, `warn_unreachable`, `exhaustive-match`, zero `# type: ignore` in `src/`) and `basedpyright --strict` (`reportAny = "error"`, `reportExplicitAny = "error"`, `reportUnusedCallResult = "error"`, `reportUnnecessaryComparison = "error"`, `reportMatchNotExhaustive = "error"`).
- **Architecture boundaries (`import-linter`):** All declared layer and isolation contracts kept.
- **Structural AST rules (`ast-grep`):** Run `ast-grep test` and `ast-grep scan` directly via the `ast-grep` CLI against the project config.
- **Test suites (`pytest`):** Full suite and `pytest -m property --fail-on-skip` pass with zero unexpected skips.
