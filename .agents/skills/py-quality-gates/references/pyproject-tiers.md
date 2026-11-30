# Canonical Tier 0–3 `pyproject.toml`, `import-linter`, `radon` & `ast-grep`

## Contents

- [1. Composable PEP 735 Dev Floors (2026)](#1-composable-pep-735-dev-floors-2026)
- [2. Tier 2 Strict Functional Core & Workspace Typing](#2-tier-2-strict-functional-core--workspace-typing)
- [3. Coverage (`exclude_also`) & `mutmut>=3.3.0`](#3-coverage-exclude_also--mutmut330)
- [4. Six-Contract Hexagonal `[tool.importlinter]`](#4-six-contract-hexagonal-toolimportlinter)
- [5. Workspace-Safe `radon` Guard & Repository `sgconfig.yml`](#5-workspace-safe-radon-guard--repository-sgconfigyml)

## 1. Composable PEP 735 Dev Floors (2026)

Pin all developer tools under PEP 735 `[dependency-groups]` (never `[project.optional-dependencies] dev`) with 2026 floors matching `pydantic>=2.12`, `mypy>=2.2`, `typing-extensions>=4.13`, `basedpyright>=1.39`, `mutmut>=3.3.0`, and `import-linter>=2.17`:

```toml
[dependency-groups]
lint = ["ruff>=0.15", "radon>=6.0.1"]
typecheck = ["mypy>=2.2", "basedpyright>=1.39", "typing-extensions>=4.13"]
test = ["pytest>=9.0", "pytest-cov>=6.0", "hypothesis>=6.150", "jsonschema>=4.23"]
arch = ["import-linter>=2.17", "mutmut>=3.3.0"]
dev = [
  { include-group = "lint" },
  { include-group = "typecheck" },
  { include-group = "test" },
  { include-group = "arch" },
]
```

## 2. Tier 2 Strict Functional Core & Workspace Typing

Never add a `[[tool.mypy.overrides]] module = ["tests.*"] disallow_untyped_defs = false` loophole — keep `tests/` strictly typed so `typing.assert_type` and `@pytest.mark.typing` stay sound. In `uv` workspaces, declare explicit `files = [...]` alongside `mypy_path = [...]` so bare `uv run --locked mypy` succeeds with zero extra arguments:

```toml
[tool.ruff]
target-version = "py312"
line-length = 100
src = ["src", "packages/*/src", "packages/*/tests", "tests"]

[tool.ruff.lint]
select = [
  "E", "F", "I", "B", "UP", "SIM", "RUF", "C90",
  "PT", "RET", "ARG", "BLE", "TRY", "T20", "S",
]
ignore = ["E501"]

[tool.ruff.lint.mccabe]
max-complexity = 8

[tool.ruff.lint.per-file-ignores]
"**/tests/**" = ["S101", "ARG", "T20", "TRY003", "S603"]
"**/cli/**" = ["T20"]

[tool.mypy]
python_version = "3.12"
plugins = ["pydantic.mypy"]
strict = true
warn_unreachable = true
explicit_package_bases = true
mypy_path = ["typings", "src", "packages/core/src", "packages/cli/src"]
files = ["src", "packages/core/src", "packages/cli/src", "tests"]
enable_error_code = ["ignore-without-code", "redundant-expr", "truthy-bool", "exhaustive-match"]

[tool.pydantic-mypy]
init_forbid_extra = true
init_typed = true
warn_required_dynamic_aliases = true

[[tool.mypy.overrides]]
module = ["my_core.domain.*"]
disallow_any_explicit = true

[tool.basedpyright]
pythonVersion = "3.12"
include = ["src", "packages/*/src", "tests"]
stubPath = "typings"
typeCheckingMode = "strict"
reportAny = "error"
reportExplicitAny = "error"
reportUnusedCallResult = "error"
reportUnnecessaryComparison = "error"
reportMatchNotExhaustive = "error"

# Advisory fast-watch Rust checker (separate from mypy + basedpyright merge gates):
[tool.ty.environment]
python-version = "3.12"

[tool.ty.src]
include = ["src", "packages/*/src"]

[tool.ty.rules]
unresolved-import = "error"
invalid-argument-type = "error"
```

### `pyrightconfig.json` Decision Rule

- **Uniform Python floor & single locked `.venv` (default):** Put `[tool.basedpyright] include = ["src", "packages/*/src"]` in root `pyproject.toml` and do **not** create `pyrightconfig.json`.
- **Multi-version or disjoint-venv monorepos ONLY:** Create root `pyrightconfig.json` with explicit `executionEnvironments` and **delete `[tool.basedpyright]` from `pyproject.toml`** (`pyrightconfig.json` silently shadows `[tool.basedpyright]` whenever both exist).

## 3. Coverage (`exclude_also`) & `mutmut>=3.3.0`

Use `exclude_also` (`coverage>=7.2`) instead of `exclude_lines` so built-in defaults are extended safely without losing `pragma: no cover` on non-domain boundaries. Pin `mutmut>=3.3.0` (`3.2.0` ignores `[tool.mutmut]` in `pyproject.toml`; `paths_to_mutate` works on `3.3.x`, while newer `3.x` releases prefer `source_paths = ["src/"]` with `paths_to_mutate` kept as a deprecated fallback):

```toml
[tool.pytest.ini_options]
minversion = "9.0"
testpaths = ["packages", "tests"]
addopts = ["--import-mode=importlib", "-ra", "--strict-markers", "--strict-config"]
markers = [
  "property: Hypothesis property-based test",
  "typing: Batched dual-checker negative typing contract test",
  "slow: Long-running integration test",
]

[tool.coverage.run]
branch = true
parallel = true
sigterm = true
source = ["src", "packages"]
omit = ["*/tests/*"]

[tool.coverage.report]
fail_under = 85
show_missing = true
exclude_also = [
  "if TYPE_CHECKING:",
  "assert_never\\(",
  "@overload",
  "raise NotImplementedError",
]

[tool.mutmut]
# Use paths_to_mutate on mutmut 3.3.x; newer 3.x releases also accept source_paths = ["src/"].
paths_to_mutate = ["src/"]
also_copy = ["tests/"]
pytest_add_cli_args = ["--import-mode=importlib", "--fail-on-skip", "-x", "-q"]
```

## 4. Six-Contract Hexagonal `[tool.importlinter]`

Single canonical owner of the 6-contract FCIS & hexagonal boundary TOML (architectural semantics live in `py-functional-arch` prose):

```toml
[tool.importlinter]
include_external_packages = true
root_packages = ["my_core", "my_adapter_http", "my_adapter_sql", "my_cli"]

[[tool.importlinter.contracts]]
name = "1. Intra-package FCIS inward layers"
type = "layers"
layers = ["my_core.cli", "my_core.shell", "my_core.runtime", "my_core.ports", "my_core.domain"]

[[tool.importlinter.contracts]]
name = "2. Pure domain forbids stdlib I/O and frameworks"
type = "forbidden"
source_modules = ["my_core.domain"]
forbidden_modules = [
  "subprocess", "shutil", "socket", "urllib", "fcntl",
  "httpx", "sqlalchemy", "typer", "click", "rich", "pluggy",
]

[[tool.importlinter.contracts]]
name = "3. Tier-0 hot-path shims forbid heavy dependencies"
type = "forbidden"
source_modules = ["my_core.shims"]
forbidden_modules = ["pydantic", "typer", "rich", "structlog", "yaml", "rpds"]

[[tool.importlinter.contracts]]
name = "4. Core never imports integration adapters directly"
type = "forbidden"
source_modules = ["my_core"]
forbidden_modules = ["my_adapter_http", "my_adapter_sql"]

[[tool.importlinter.contracts]]
name = "5. Sibling integration adapters remain mutually independent"
type = "independence"
modules = ["my_adapter_http", "my_adapter_sql"]

[[tool.importlinter.contracts]]
name = "6. Anti-corruption vendor SDK seam with stale-exemption alerting"
type = "forbidden"
source_modules = ["my_core", "my_cli"]
forbidden_modules = ["vendor_sdk"]
ignore_imports = ["my_core.shell.vendor_adapter -> vendor_sdk"]
unmatched_ignore_imports_alerting = "error"
```

## 5. Workspace-Safe `radon` Guard & Repository `sgconfig.yml`

`radon cc -n C` exits `0` even when Grade-C+ violations appear on stdout, and naive `src` paths silently pass when a monorepo places code under `packages/*/src`. Always discover existing source roots, fail closed if zero `.py` files match, check `radon`'s exit status FIRST (`|| exit $?`), then fail if stdout is non-empty:

```bash
check_radon_gate() {
  local -a targets=()
  [[ -d src ]] && targets+=(src)
  local pkg_src
  for pkg_src in packages/*/src; do
    [[ -d "$pkg_src" ]] && targets+=("$pkg_src")
  done
  if [[ ${#targets[@]} -eq 0 ]]; then
    echo "radon gate error: no src/ or packages/*/src directory found" >&2
    return 1
  fi
  if ! find "${targets[@]}" -type f -name '*.py' -print -quit | grep -q .; then
    echo "radon gate error: zero .py files under ${targets[*]}" >&2
    return 1
  fi
  local out
  out=$(uv run --locked radon cc -n C "${targets[@]}") || return $?
  if [[ -n "$out" ]]; then
    printf '%s\n' "$out" >&2
    return 1
  fi
}
```

Wire project structural rules in root `sgconfig.yml` with explicit `ruleDirs` and `testConfigs` (no wildcards — `ast-grep` does not expand globs in `sgconfig.yml`; express regex exclusions with composite `all` + `not` because Rust's linear-time `regex` forbids lookaround `(?!)`):

```yaml
ruleDirs:
  - rules/python
testConfigs:
  - testDir: rule-tests/python
```

Always gate both `ast-grep test --config sgconfig.yml` and `ast-grep scan --config sgconfig.yml`.
