# Test Diff Review Lens (`tests/` and `conftest.py`)

This reference is loaded by `py-review` Stage 4 when reviewing pull requests touching `tests/**`, `test_*.py`, `*_test.py`, or `conftest.py`. Every finding must cite exact `file:line`, quote the offending AST/code, and verify the claim against the active suite configuration before reporting.

## Gate 1 — Zero-Skip & Exit-Code Integrity

- Flag any `@pytest.mark.skip`, `@pytest.mark.skip(...)`, `pytest.skip(...)`, or `pytest.importorskip(...)` (`test-no-unconditional-skip`). Require fixing the dependency or using `@pytest.mark.xfail(reason="Issue #...", strict=True)`.
- Inspect `conftest.py` `--fail-on-skip` plugins:
  - Must store skipped node IDs in `pytest.StashKey[list[str]]`, never module-level lists.
  - Must ignore `hasattr(report, "wasxfail")` on **both** `pytest_collectreport` and `pytest_runtest_logreport` (`setup`/`call`/`teardown`).
  - Must overwrite `session.exitstatus` ONLY when `exitstatus in {OK, NO_TESTS_COLLECTED}` (preserving `INTERRUPTED=2`, `INTERNAL_ERROR=3`, `USAGE_ERROR=4`).
  - Self-tests must exercise a confirmed non-empty skip stash across all 6 `ExitCode`s (a syntax-error test alone is vacuous when collection fails before recording skips).

## Gate 2 — Isolation, Teardown & Determinism

- Flag wall-clock `time.sleep(...)` and unguarded non-zero `asyncio.sleep(...)` / `anyio.sleep(...)` (`test-no-wall-clock-sleep`). Require `FakeClock`, `asyncio.Event` / `asyncio.Barrier`, or `asyncio.sleep(0)`.
- Flag module-level mutable globals (`[]`, `{}`, `set()`, `Mock()`), session/module/class-scoped fixtures returning mutable containers, raw `os.environ` mutations, and removed Click `8.2+` `CliRunner(mix_stderr=...)` (`test-no-mutable-shared-state-or-raw-environ`).
- Verify every `yield` fixture annotates `-> Generator[T, None, None]` (3-arg `3.12` form) and wraps `yield` inside `try / finally` teardown.
- Verify file writes use `tmp_path` with explicit `encoding="utf-8"` and never mutate repository-tracked files.

## Gate 3 — Fake Fidelity & Mock Boundaries

- Prefer pure values (domain) and non-inheriting structural `Protocol` fakes with a static conformance witness (`_check: Port = Fake()`) + shared Port Contract Suite over `unittest.mock`.
- Flag unspecced `Mock()` / `MagicMock()` / `AsyncMock()`, `patch(...)` missing `autospec=True` / `new=`, and `patch.object(..., "_private")` (`test-no-unspecced-mock-or-private-patch`).
- Verify async fakes or mocks use `AsyncMock(spec_set=...)` (not synchronous `Mock` returning a coroutine-less value) and patch at the **lookup callsite**, not the definition module.

## Gate 4 — Hypothesis, Contracts & Typing Soundness

- Flag numeric Hypothesis deadlines (`deadline=200`, `deadline=500`) as error-class CI flake bugs (`test-hypothesis-soundness`); require `deadline=None` across `dev`/`ci`/`thorough` profiles and verify `pytest_configure` honors CLI `--hypothesis-profile`.
- Flag unregistered `st.from_type(ConstrainedModel)` on models with `@model_validator` or `FrozenMap`/`PersistentMap` fields; require `@st.composite` or `st.register_type_strategy` for scalar `NewType`s.
- Flag heavy `assume(...)` filtering that destroys shrinking; require constructive generation and `@example(...)` regression pinning.
- Check schema and typing tests:
  - Draft 2020-12 tests should check **both** `mode="validation"` and `mode="serialization"` plus Python-mode vs JSON-mode strict parity.
  - `@pytest.mark.typing` harnesses must invoke both `mypy` and `basedpyright` from `Path(sys.executable).parent` (not ambient `shutil.which`) and assert specific `(path, line, code)` diagnostics rather than raw `returncode != 0`.

## Gate 5 — Assertion Strength & Mutant-Kill Adequacy

- Flag tautological assertions (`assert True`, `assert x == x`, `assert x is x`), weak existence-only checks (`assert response is not None`), argument-blind `mock.assert_called()`, unanchored `pytest.raises(Exception)` without `match=`, and `@pytest.mark.xfail` missing `reason=` or `strict=True` (`test-no-weak-assert-or-loose-raises`).
- Flag `if/else` assertion branching inside parametrized tests and string-comma `parametrize("a,b", ...)` (Ruff `PT006`; require tuple argnames `("a", "b")`).
- Verify boundary conditions (`0`, `1`, `max`, `max + 1`, empty collections, off-by-one `<` vs `<=`) are tested so `mutmut>=3.3.0` relational and arithmetic mutants cannot survive.

## Review False-Positive Filters (Do NOT Flag)

- `assert` statements inside `tests/` (idiomatic in `pytest`; Ruff `S101` is intentionally ignored in tests).
- `await asyncio.sleep(0)` or `await asyncio.sleep(1.0)` strictly inside `async with asyncio.timeout(...)` / `anyio.fail_after(...)`.
- `pytest.mark.skipif(sys.platform == "win32", reason=...)` for genuine OS-syscall boundaries (`O_NOFOLLOW`, `os.mkfifo`).
- `st.from_type(TenantId)` in modules that explicitly register `st.register_type_strategy(TenantId, ...)`.
- `monkeypatch.setenv(...)` / `monkeypatch.delenv(...)` and function-scoped mutable fixtures.
