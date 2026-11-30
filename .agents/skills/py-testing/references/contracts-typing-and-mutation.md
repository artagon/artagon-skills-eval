# Zero-Skip Plugins, Schema Contracts, Dual-Checker Typing, Coverage & Mutation

## 1. Hardened `StashKey` `--fail-on-skip` Plugin & Non-Vacuous Self-Tests

See `assets/testing_contracts.py` for the full type-checked `FailOnSkipPlugin`. Two invariants prevent subtle regressions:

1. Exclude `hasattr(report, "wasxfail")` on **both** `pytest_collectreport` and `pytest_runtest_logreport` (`when in ("setup", "call", "teardown")`) so expected `@pytest.mark.xfail(reason=..., strict=True)` never false-fails `--fail-on-skip`.
2. Rewrite `session.exitstatus = pytest.ExitCode.TESTS_FAILED` **only** when `exitstatus in {OK, NO_TESTS_COLLECTED}`. Never overwrite `INTERRUPTED` (`2`), `INTERNAL_ERROR` (`3`), or `USAGE_ERROR` (`4`).

Prove the exit-code guard non-vacuously by parameterizing all 6 `pytest.ExitCode` values with a confirmed non-empty skip stash AND running a subprocess test that executes `pytest.skip(...)` followed by `raise KeyboardInterrupt` (asserting exit code `2`, never `1`):

```python recipe tier=2 requires=3.12
from __future__ import annotations

import pytest

_SKIPPED_KEY: pytest.StashKey[list[str]] = pytest.StashKey[list[str]]()


class _FailOnSkipPlugin:
    def __init__(self, config: pytest.Config) -> None:
        self._config = config

    @pytest.hookimpl(trylast=True)
    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if (
            report.skipped
            and not hasattr(report, "wasxfail")
            and report.when in ("setup", "call", "teardown")
        ):
            self._config.stash[_SKIPPED_KEY].append(report.nodeid)

    def pytest_sessionfinish(self, session: pytest.Session, exitstatus: int) -> None:
        if (
            bool(self._config.getoption("--fail-on-skip"))
            and self._config.stash[_SKIPPED_KEY]
            and exitstatus in {int(pytest.ExitCode.OK), int(pytest.ExitCode.NO_TESTS_COLLECTED)}
        ):
            session.exitstatus = pytest.ExitCode.TESTS_FAILED


@pytest.mark.parametrize(
    ("incoming", "expected"),
    [
        pytest.param(pytest.ExitCode.OK, pytest.ExitCode.TESTS_FAILED, id="ok-to-failed"),
        pytest.param(pytest.ExitCode.NO_TESTS_COLLECTED, pytest.ExitCode.TESTS_FAILED, id="empty"),
        pytest.param(pytest.ExitCode.TESTS_FAILED, pytest.ExitCode.TESTS_FAILED, id="failed"),
        pytest.param(pytest.ExitCode.INTERRUPTED, pytest.ExitCode.INTERRUPTED, id="interrupted"),
        pytest.param(pytest.ExitCode.INTERNAL_ERROR, pytest.ExitCode.INTERNAL_ERROR, id="internal"),
        pytest.param(pytest.ExitCode.USAGE_ERROR, pytest.ExitCode.USAGE_ERROR, id="usage"),
    ],
)
def test_sessionfinish_preserves_fatal_exit_codes(
    incoming: pytest.ExitCode, expected: pytest.ExitCode
) -> None:
    config = pytest.Config.fromdictargs({"fail_on_skip": True}, [])
    config.option.fail_on_skip = True
    config.stash[_SKIPPED_KEY] = []
    session = pytest.Session.from_config(config)
    plugin = _FailOnSkipPlugin(config)

    report = pytest.TestReport(
        nodeid="tests/test_sample.py::test_skipped",
        location=("tests/test_sample.py", 1, "test_skipped"),
        keywords={},
        outcome="skipped",
        longrepr=("tests/test_sample.py", 2, "Skipped"),
        when="call",
    )
    plugin.pytest_runtest_logreport(report)
    assert config.stash[_SKIPPED_KEY] == ["tests/test_sample.py::test_skipped"]
    session.exitstatus = incoming
    plugin.pytest_sessionfinish(session, int(incoming))
    assert int(session.exitstatus) == int(expected)
```

## 2. Draft 2020-12 Validation + Serialization Schemas & Golden Contracts

Validate **both** `mode="validation"` and `mode="serialization"` JSON Schemas with `jsonschema.Draft202012Validator.check_schema`, assert Python-mode vs JSON-mode strict parity (`model_validate(json.loads(raw))` == `model_validate_json(raw)`), and compare deterministic `json.dumps(schema, indent=2, sort_keys=True) + "\n"` against committed golden files (refusing `UPDATE_GOLDENS=1` whenever `CI` is set). For constant-time `hmac.compare_digest` `PROVENANCE.json` verification, consume the verifier owned by `py-security`.

```python recipe tier=2 requires=3.12
from __future__ import annotations

import json

from jsonschema import Draft202012Validator
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter


class AuditRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, populate_by_name=True)

    run_id: str = Field(alias="runId", min_length=1)
    score: int = Field(ge=0, le=100)


_ADAPTER: TypeAdapter[AuditRecord] = TypeAdapter(AuditRecord)


def test_draft_2020_12_validation_and_serialization_parity() -> None:
    val_schema = _ADAPTER.json_schema(mode="validation", by_alias=True)
    ser_schema = _ADAPTER.json_schema(mode="serialization", by_alias=True)
    Draft202012Validator.check_schema(val_schema)
    Draft202012Validator.check_schema(ser_schema)

    raw_json = '{"runId": "run-01", "score": 95}'
    from_json = _ADAPTER.validate_json(raw_json)
    from_python = _ADAPTER.validate_python(json.loads(raw_json))
    assert from_json == from_python

    dumped = json.loads(_ADAPTER.dump_json(from_json, by_alias=True))
    Draft202012Validator(val_schema).validate(dumped)
    Draft202012Validator(ser_schema).validate(dumped)
```

## 3. Positive `typing.assert_type` & Batched Dual-Checker `@pytest.mark.typing`

Use `typing.assert_type(expr, Expected)` (binding the return value to a local variable under `reportUnusedCallResult = "error"`) for zero-subprocess positive type inference proofs. For negative compile-time contracts (proving raw strings fail `RedactedStr`, frozen mutations fail, nominal `NewType` swaps fail), run **both** `mypy>=2.2 --no-incremental --show-error-codes` and `basedpyright>=1.39 --outputjson` resolved strictly from `Path(sys.executable).parent` in **one batched invocation** asserting exact `(path, line, code)` diagnostics:

```python recipe tier=2 requires=3.12
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest


def _parse_mypy_lines(stdout: str) -> set[tuple[str, int, str]]:
    found: set[tuple[str, int, str]] = set()
    for line in stdout.splitlines():
        if "[" not in line or "]" not in line or ":" not in line:
            continue
        parts = line.split(":", 3)
        if len(parts) >= 3 and parts[1].strip().isdigit():
            code = line.rsplit("[", 1)[1].split("]", 1)[0]
            found.add((Path(parts[0]).name, int(parts[1]), code))
    return found


def _parse_pyright_json(stdout: str) -> set[tuple[str, int, str]]:
    doc = json.loads(stdout)
    found: set[tuple[str, int, str]] = set()
    for diag in doc.get("generalDiagnostics", ()):
        if diag.get("severity") == "error":
            name = Path(str(diag["file"])).name
            line = int(diag["range"]["start"]["line"]) + 1
            rule = str(diag.get("rule", ""))
            found.add((name, line, rule))
    return found


@pytest.mark.typing
def test_batched_dual_checker_rejects_exact_locations(tmp_path: Path) -> None:
    sample = tmp_path / "neg_frozen.py"
    sample.write_text(
        "from dataclasses import dataclass\n"
        "@dataclass(frozen=True, slots=True)\n"
        "class Box:\n"
        "    value: int\n"
        "box = Box(value=1)\n"
        "box.value = 2\n",
        encoding="utf-8",
    )
    venv_bin = Path(sys.executable).parent
    mypy_proc = subprocess.run(
        [str(venv_bin / "mypy"), "--strict", "--no-incremental", "--show-error-codes", str(sample)],
        capture_output=True,
        text=True,
        check=False,
    )
    pyright_proc = subprocess.run(
        [str(venv_bin / "basedpyright"), "--outputjson", str(sample)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert ("neg_frozen.py", 6, "misc") in _parse_mypy_lines(mypy_proc.stdout)
    assert ("neg_frozen.py", 6, "reportAttributeAccessIssue") in _parse_pyright_json(
        pyright_proc.stdout
    )
```

## 4. Branch Coverage (`pytest-cov`) & Mutation Testing (`mutmut>=3.3.0`)

Canonical `[tool.coverage.*]` (`exclude_also`, `branch = true`, `parallel = true`, `sigterm = true`) and `[tool.mutmut]` TOML tables live in `py-quality-gates`. Execute branch gates with:

```bash
uv run --locked pytest --import-mode=importlib --fail-on-skip \
  --cov=my_pkg --cov-branch --cov-report=term-missing --cov-fail-under=85
```

- **Triage `BrPart` jump arrows (`42->45`):** Each arrow indicates an untaken branch; add boundary or error-path tests rather than `# pragma: no cover` (banned in `domain/` by `gate-no-pragma-no-cover-in-domain`).
- **Subprocess coverage:** With `parallel = true` + `COVERAGE_PROCESS_START=pyproject.toml`, run `uv run --locked coverage combine && uv run --locked coverage report --fail-under=85` so CLI subprocess tests count toward branch coverage.
- **Mutation testing (`mutmut>=3.3.0`, never `3.2.0`):** `mutmut 3.2.0` ignores `[tool.mutmut]` in `pyproject.toml`; pin `mutmut>=3.3.0` (`paths_to_mutate = ["src/"]` works in `3.3.x`, while newer `3.x` releases prefer `source_paths = ["src/"]` with `paths_to_mutate` deprecated-but-supported). Run:

```bash
uv run --locked mutmut run
uv run --locked mutmut results
uv run --locked mutmut show my_pkg.domain.pricing.x_apply_discount__mutmut_1
```

- **Target kill rate:** `>= 85%` in `domain/`. One Hypothesis property typically kills dozens of relational (`<` vs `<=`) and arithmetic (`+` vs `-`) mutants simultaneously.
- **Equivalent mutants & spawn fallback:** Never put `# pragma: no mutate` on domain conditionals (caught by `gate-no-pragma-no-cover-in-domain`). Because `mutmut 3.x` uses POSIX `fork()`, use `cosmic-ray` (`cosmic-ray init` / `exec` / `dump`) when Windows, spawn-only isolation, or multi-threaded C extensions conflict with `fork()`.
