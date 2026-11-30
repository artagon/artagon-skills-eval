---
name: py-quality-gates
description: "Configures Python pyproject.toml quality gates, ruff, radon cc -n C, mypy, basedpyright, ty, import-linter, ast-grep, prek, pre-commit, CI workflows, and Stop hook scripts. Use when setting up linters, formatters, git commit hooks, .pre-commit-config.yaml, mypy_path, execution environments, mirrors-mypy local hooks, exit-safe radon guards, or lint_gate.py. Do not use for writing tests (py-testing), uv packaging or releases (py-packaging-uv), refactoring code (py-craft-refactor), or PR reviews (py-review)."
license: 'Apache-2.0 AND MIT'
compatibility: 'Requires Python 3.12+, git, and uv. Dev tools: ruff>=0.15, mypy>=2.2, typing-extensions>=4.13, basedpyright>=1.39, radon>=6.0.1, pytest>=9.0, import-linter>=2.17, mutmut>=3.3.0, ast-grep>=0.51.0, prek or pre-commit.'
metadata:
  owner: artagon
  version: "3.0.0"
---

# Python Quality Gates, Tool Tiers, Hooks & CI

Skill marker: `artagon-python/py-quality-gates/v3`.

Sole canonical owner of Tier 0–3 `pyproject.toml` tool configurations (`[dependency-groups]` version floors, `ruff`, `mypy`, `pydantic-mypy`, `basedpyright`, `ty`, `pytest`, `coverage`, `mutmut`, 6-contract `import-linter`), workspace-safe `radon` complexity guards, `sgconfig.yml` `ast-grep` wiring, `prek`/`pre-commit`, SHA-pinned CI matrices (`3.12`–`3.14t`), scoped Claude Code permissions, and the check-only Stop hook `scripts/lint_gate.py`.

## Reference Router

| Need | Reference |
| --- | --- |
| Complete Tier 0–3 `pyproject.toml` blocks (2026 floors, workspace `mypy`, `basedpyright`/`pyrightconfig.json` rule, `[tool.ty]`, `exclude_also`, `[tool.mutmut]`, 6-contract `[tool.importlinter]`, workspace-safe `radon`, `sgconfig.yml`) | [Tiered pyproject.toml Configuration](references/pyproject-tiers.md) |
| `prek` / `pre-commit` (`uv run --locked`), SHA-pinned `3.12`–`3.14t` GitHub Actions CI, `scripts/lint_gate.py` Stop-hook protocol & security boundary, scoped `.claude/settings.local.json` permissions | [Hooks, CI Pipelines, and Permissions](references/hooks-ci-and-permissions.md) |

Executable script and rule assets bundled in this skill:

- Check-only Claude Code Stop hook (`< 250` LOC, `CC <= 8`, `shell=False`): [lint_gate.py](scripts/lint_gate.py).
- Live-tested `ast-grep` rule pack (`3` `gate-*` rules): [ast-grep config](assets/ast-grep/sgconfig.yml).

Plain-text sibling boundaries:

- Writing `pytest`, Hypothesis, schema, typing, coverage, and `mutmut` test suites: `py-testing`.
- `[build-system]`, `[project]`, `[tool.uv.workspace]`, Dockerfiles, and PyPI releases: `py-packaging-uv`.
- Complexity splitting, dead-code cleanup, and Python `3.12`–`3.14` refactors: `py-craft-refactor`.
- Read-only PR diff review orchestration invoking these static gates: `py-review`.

## 1. Four-Tier Quality Gate Matrix

| Tier | Ruff & Complexity | Type Checkers | Architecture, Tests & Structural Gates |
| --- | --- | --- | --- |
| **Tier 0** (Stdlib Hot Path) | `E,F,I,B,UP,SIM,RUF,C90`, `line-length = 100`, `C90 <= 10`, workspace-safe `radon cc -n C` | `mypy>=2.2 --strict` (`exhaustive-match`, 0 ignores in `src/`), `basedpyright>=1.39` `strict` | `pytest --import-mode=importlib --strict-config --fail-on-skip` + Hypothesis |
| **Tier 1** (Baseline Package) | Tier 0 canonical `pyproject.toml` | Tier 0 + `pydantic>=2.12` `pydantic.mypy` (`init_forbid_extra`, `init_typed`) | PEP 561 `py.typed`, Draft 2020-12 schema parity, `exclude_also` coverage |
| **Tier 2** (Strict Functional Core) | Tier 1 + `PT,RET,ARG,BLE,TRY,T20,S`, `C90 <= 8` | Tier 1 + `disallow_any_explicit`; `basedpyright` `reportAny`/`reportExplicitAny`/`reportUnusedCallResult`/`reportMatchNotExhaustive`/`reportUnnecessaryComparison = "error"` | Tier 1 + `RuleBasedStateMachine`, batched dual-checker `@pytest.mark.typing` |
| **Tier 3** (Hexagonal Monorepo) | Tier 1 or 2 + `C90 <= 8`, `<= 300` LOC module target | Tier 1 or 2 across `uv` workspace `files = [...]` | Branch coverage `>= 85%`, `mutmut>=3.3.0`, 6-contract `import-linter`, `ast-grep` suite, `py-security` SPDX audit |

### `v3.0.0` Strict-Superset Delta Over `docs/python-architecture-rules.md`

`v3.0.0` refines `docs/python-architecture-rules.md` strictly upward while preserving Tier 1–3 compatibility:

| Dimension | `docs/python-architecture-rules.md` Baseline | `v3.0.0` Strict-Superset Refinement |
| --- | --- | --- |
| **Deferred annotations** | `from __future__ import annotations` in every module | Retain PEP 563 on `3.12`–`3.13` dual-version packages; adopt native PEP 649/749 `annotationlib` on `>=3.14`-only packages (`py-type-design`) |
| **Explicit `Any` in `src/`** | Legacy `deep_freeze`/`FrozenMap` helper examples use `Any` | Zero explicit `Any` anywhere in `src/` (use `object` + `TypeIs`, `JsonValue`, `TypedDict`, `Protocol`; enforced by `basedpyright` + `ast-grep`) |
| **Generic syntax** | Mixed legacy `TypeVar(...)` and PEP 695 | Exclusively PEP 695 inline generics (`class Box[T]`, `def f[T]`, `type Alias[K, V] = ...`) across `3.12+` |

## 2. Canonical Tier-1 Baseline `pyproject.toml` (2026 Floors)

Full Tier 0–3 templates (`[tool.ty]`, `[tool.importlinter]`, `[tool.mutmut]`, `[tool.coverage.*]`, workspace `mypy`, `pyrightconfig.json`) live in [Tiered pyproject.toml Configuration](references/pyproject-tiers.md):

```toml
[dependency-groups]
dev = [
  "basedpyright>=1.39",
  "hypothesis>=6.150",
  "import-linter>=2.17",
  "jsonschema>=4.23",
  "mutmut>=3.3.0",
  "mypy>=2.2",
  "pytest>=9.0",
  "pytest-cov>=6.0",
  "radon>=6.0.1",
  "ruff>=0.15",
  "typing-extensions>=4.13",
]

[tool.ruff]
target-version = "py312"
line-length = 100
src = ["src", "tests"]

[tool.ruff.lint]
select = ["E", "F", "I", "B", "UP", "SIM", "RUF", "C90"]
ignore = ["E501"]

[tool.ruff.lint.mccabe]
max-complexity = 10

[tool.ruff.lint.per-file-ignores]
"tests/**/*.py" = ["S101"]

[tool.mypy]
python_version = "3.12"
strict = true
mypy_path = ["src"]
packages = ["my_pkg"]
plugins = ["pydantic.mypy"]
warn_unreachable = true
enable_error_code = ["ignore-without-code", "redundant-expr", "truthy-bool", "exhaustive-match"]

[tool.pydantic-mypy]
init_forbid_extra = true
init_typed = true
warn_required_dynamic_aliases = true

[tool.basedpyright]
pythonVersion = "3.12"
include = ["src"]
typeCheckingMode = "strict"
reportMatchNotExhaustive = "error"
reportUnnecessaryComparison = "error"
reportMissingTypeStubs = false

[tool.pytest.ini_options]
minversion = "9.0"
testpaths = ["tests"]
addopts = ["--import-mode=importlib", "-ra", "--strict-markers", "--strict-config"]
```

## 3. Six-Gate CLI Verification & Dual-Checker Policy

Run all gates with `uv run --locked` (atomically rejecting stale `uv.lock`) and the workspace-safe exit-preserving `radon` guard (which fails closed if zero `.py` source files exist OR if `radon` exits non-zero OR prints any Grade-C+ function):

```bash
uv run --locked ruff check src tests
uv run --locked ruff format --check src tests
mapfile -t py_dirs < <(find src packages -maxdepth 2 -type d -name src 2>/dev/null || true)
[[ ${#py_dirs[@]} -gt 0 ]] || py_dirs=(src)
find "${py_dirs[@]}" -name '*.py' -print -quit | grep -q . || { echo "No .py sources found" >&2; exit 1; }
out=$(uv run --locked radon cc -n C "${py_dirs[@]}") || exit $?
if [[ -n "$out" ]]; then printf '%s\n' "$out" >&2; exit 1; fi
uv run --locked mypy
uv run --locked basedpyright
PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 \
  uv run --locked pytest -p hypothesispytest --import-mode=importlib --fail-on-skip -q
```

- **Why both `mypy>=2.2` and `basedpyright>=1.39`:** `mypy` executes `pydantic.mypy` and `exhaustive-match`; `basedpyright` enforces `reportAny`, `reportExplicitAny`, `reportUnusedCallResult`, and fast IDE parity. Astral's `ty` and Meta's `pyrefly` are advisory fast-watch lanes (`[tool.ty]` in `references/pyproject-tiers.md`), not merge-gate replacements yet. Do not require PEP 728 `TypedDict(..., closed=True)` until `mypy` reaches parity.
- **Stop hook (`scripts/lint_gate.py`, check-only):** Install under `~/.claude/settings.json` `hooks.Stop` ONLY on explicit user request with `"timeout": 180` (above internal `150`s default / `170`s clamp). It runs `shell=False` direct `.venv/bin/<tool>` (never sourcing `activate`), emits **empty stdout (`exit 0`)** on pass (retiring legacy `"approve"` and `LINT_GATE_AUTOFIX`), and fails closed with `{"decision": "block", "reason": ...}` JSON on errors. See [Hooks, CI Pipelines, and Permissions](references/hooks-ci-and-permissions.md) for Stop-hook JSON and `.claude/settings.local.json` least-privilege rules.

## 4. Quality-Gate Anti-Patterns (`ast-grep`)

```bash
ast-grep scan --config skills/py-quality-gates/assets/ast-grep/sgconfig.yml src/
```

| Rule ID | Severity | Mechanical Check |
| --- | --- | --- |
| `gate-no-unscoped-suppression-comments` | `error` | Bans `# type: ignore`, `# pyright: ignore`, `# basedpyright: ignore`, `# ty: ignore`, and bare `# noqa` |
| `gate-no-pragma-no-cover-in-domain` | `error` | Bans `# pragma: no cover`, `# pragma: no branch`, and `# pragma: no mutate` in `**/domain/**` |
| `gate-no-legacy-stop-hook-approve` | `error` | Bans legacy `{"decision": "approve"}` and invalid `{"decision": "stop"}` in Stop hooks |

## Harmless invocation

Example: `py-quality-gates audit pyproject.toml, .pre-commit-config.yaml, and .claude/settings.local.json`.

Inspect `pyproject.toml`, `pyrightconfig.json`, `sgconfig.yml`, `.pre-commit-config.yaml`, CI workflows, and Claude settings read-only for outdated floors, `tests.*` typing loopholes, shadowed `pyrightconfig.json`, `exclude_lines` clobbering, unpinned CI actions, legacy `"approve"` Stop hooks, or unsafe permission globs without modifying files. Report `mutations=none`.

## Output contract

Return these verifiable items:

- Selected tier (`Tier 0`–`Tier 3`) and exact config/hook/CI files created or updated.
- Confirmation of 2026 floors (`ruff>=0.15`, `mypy>=2.2`, `basedpyright>=1.39`, `pydantic>=2.12`, `mutmut>=3.3.0`), zero `tests.*` typing loopholes, `exclude_also`, workspace-safe `radon`, and empty-stdout Stop-hook protocol.
- Exact outputs from `ruff`, `radon`, `mypy`, `basedpyright`, `lint-imports`, `ast-grep test`/`scan`, and `prek`/`pre-commit` (or `not checked` if unexecuted).
