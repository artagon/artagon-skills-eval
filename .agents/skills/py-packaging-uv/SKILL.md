---
name: py-packaging-uv
description: "Manages Python uv projects, lockfiles, wheels, and PyPI releases. Use when running uv lock, uv sync, uv run --frozen, src layout scaffolding, py.typed, workspaces, PEP 621/639/723/735 dependency-groups, uv_build, hatchling, hatch-vcs, cibuildwheel, [project.entry-points] console scripts, importlib.resources.files, .whl builds, Dockerfiles, or PEP 740 SLSA Trusted Publisher attestations. Do not use for FCIS layer architecture or ports (py-functional-arch), supply-chain SPDX audits (py-security), or linter and CI gate setup (py-quality-gates)."
license: 'Apache-2.0 AND MIT'
compatibility: 'Requires Python 3.12+ and uv>=0.7. Build backends: uv_build, hatchling (+ hatch-vcs), maturin, or scikit-build-core. Publishing uses GitHub Actions OIDC + PEP 740 attestations.'
metadata:
  owner: artagon
  version: "3.0.0"
---

# Python `uv` Workspaces, Packaging, Containers & Releases

Skill marker: `artagon-python/py-packaging-uv/v3`.

Manage Python `3.12+` project files, `src/` and multi-package `uv` workspaces, PEP 517/561/621/639/723/735 packaging metadata, reproducible lockfiles, hardened non-root containers, wheel audits, and OIDC + PEP 740 attested PyPI releases.

## Reference Router

Load only the reference matching the packaging task:

| Need | Reference |
| --- | --- |
| Multi-package `[tool.uv.workspace]`, `[tool.uv.sources]`, `exclude-newer`, PEP 735 `include-group`, PEP 723 `# /// script`, hardened non-root `@sha256` Dockerfiles (`COPY LICENSE* ./`, `PYTHONSAFEPATH=1`) | [Workspaces, PEP 723/735, and Hardened Containers](references/workspaces-and-containers.md) |
| `uv_build` vs `hatchling`/`hatch-vcs` vs `maturin`/`scikit-build-core`, `[project.entry-points]`, `importlib.resources.files()`, `PYTHONOPTIMIZE=1`-safe wheel audit, SHA-pinned OIDC + PEP 740 release CI | [Build Backends, Wheel Audit, and OIDC Release](references/build-wheel-audit-and-release.md) |
| Manifest-only project scaffolding: `src/` & workspace directory trees, file-to-owner skill map, `uv init` commands, and minimal `[build-system]`/`[project]` header | [Project Scaffolding Manifest](references/project-scaffolding.md) |

Reusable canonical assets bundled in this skill:

- Zero-`assert`, `PYTHONOPTIMIZE=1`-safe wheel metadata and `py.typed` verifier: [verify_wheel.py](assets/verify_wheel.py).
- Live-tested `ast-grep` rule pack (`4` `pkg-*` rules): [ast-grep config](assets/ast-grep/sgconfig.yml).

Plain-text sibling boundaries:

- Canonical PEP 735 dev tool version floors and ALL `[tool.ruff/mypy/basedpyright/ty/pytest/coverage/mutmut/importlinter]` TOML tables: `py-quality-gates`.
- FCIS inward dependency layers, Effect `Protocol` ports, and pure domain design: `py-functional-arch`.
- 4-step transitive SPDX boolean license policy, `uv.lock` sdist/wheel hash auditing, and `PROVENANCE.json`: `py-security`.
- Typer + Rich CLI implementation behind `[project.scripts]`: `py-cli`.

## 1. Build Backend Selection Matrix

| Package Shape | Recommended Backend | When to Choose |
| --- | --- | --- |
| Pure Python `src/` package (static version) | **`uv_build`** (`uv_build>=0.7.19,<0.12.0`) | Default: zero-Python Rust backend enforcing `src/<pkg>/`, PEP 561 `py.typed`, and PEP 639 metadata out of the box |
| Pure Python + Git-tag versioning or build hooks | **`hatchling`** (`hatchling>=1.27`) + `hatch-vcs` | Need dynamic VCS versions, custom build plugins, or explicit package-selection glob overrides |
| Rust / PyO3 native extension | **`maturin`** (`maturin>=1.8`) | Compiled Rust modules (supports `3.13t`/`3.14t` `gil_used = false`) |
| C / C++ / nanobind / CMake extension | **`scikit-build-core`** (`scikit-build-core>=0.11`) | CMake-driven native extensions built via `cibuildwheel` |

## 2. Canonical `pyproject.toml` Packaging Header (PEP 621 + PEP 639 + PEP 735)

Ship every distributable Python `3.12+` package in `src/<pkg>/` with an empty `py.typed` marker and an explicit `__all__` facade using absolute imports (`pkg-no-wildcard-or-relative-imports`). Omit deprecated `License :: OSI Approved :: ...` classifiers whenever declaring PEP 639 string `license` + `license-files`:

```toml
[build-system]
requires = ["uv_build>=0.7.19,<0.12.0"]
build-backend = "uv_build"

[project]
name = "my-package"
version = "1.0.0"
description = "Typed Python 3.12+ library and CLI distribution."
readme = "README.md"
requires-python = ">=3.12"
license = "Apache-2.0 AND MIT"
license-files = ["LICENSE", "NOTICE*"]
authors = [{ name = "Maintainer Name", email = "maintainer@example.invalid" }]
classifiers = [
  "Programming Language :: Python :: 3",
  "Programming Language :: Python :: 3.12",
  "Programming Language :: Python :: 3.13",
  "Programming Language :: Python :: 3.14",
  "Typing :: Typed",
]
dependencies = ["pydantic>=2.12,<3.0"]

[project.optional-dependencies]
cli = ["typer>=0.15", "rich>=13.9"]

[project.scripts]
my-tool = "my_package.cli.app:entrypoint"

[project.entry-points."my_package.plugins"]
builtin = "my_package.shell.builtin_plugin:BuiltinPlugin"

[tool.uv]
exclude-newer = "7 days"

# Append canonical [dependency-groups] dev floors and Tier 0-3 [tool.*] blocks from py-quality-gates.
```

## 3. Lockfile Contract: `--locked` vs `--frozen` & Clean Builds

- **CI and pre-push (`--locked`):** Always run `uv sync --locked` and `uv run --locked <cmd>`. Unlike `--frozen` (which silently ignores `pyproject.toml` -> `uv.lock` staleness!), `--locked` atomically asserts `uv.lock` matches `pyproject.toml` without mutating the lockfile.
- **Air-gapped sandboxes & read-only hooks (`--offline --frozen --no-sync`):** Reserve `--offline --frozen --no-sync` strictly for offline sandboxes and sub-second hooks executing against an already-synced `.venv`.
- **Workspace wheel isolation (`--no-sources`):** Build publishable distributions with `uv build --package <pkg> --no-sources` so `[tool.uv.sources]` workspace overrides never hide missing published dependencies.
- **Verify built wheels under `-O` (`PYTHONOPTIMIZE=1`):** Never use Python `assert` inside release checks; run `verify_wheel.py` with `python3 -B -O`:

```bash
rm -rf dist/
uv build --package my-package --no-sources
python3 -B -O skills/py-packaging-uv/assets/verify_wheel.py dist/*.whl
```

## 4. Packaging Hygiene & Anti-Patterns (`ast-grep`)

Run the skill rule pack directly on source packages:

```bash
ast-grep scan --config skills/py-packaging-uv/assets/ast-grep/sgconfig.yml src/
```

| Rule ID | Severity | Mechanical Check |
| --- | --- | --- |
| `pkg-no-sys-path-mutation` | `error` | Bans `sys.path` / `sys.meta_path` `.insert`/`.append`/`.extend`/`+=`/`=` mutations |
| `pkg-no-wildcard-or-relative-imports` | `error` | Bans `from x import *` and relative `from .x import y` imports |
| `pkg-no-legacy-packaging-imports` | `error` | Bans `pkg_resources`, `distutils`, `imp`, and deprecated `importlib.resources` helpers |
| `pkg-no-import-time-side-effects` | `error` | Bans top-level `load_dotenv()`, `basicConfig()`, `entry_points()`, engines, clients, `*Settings()` |

## Harmless invocation

Example: `py-packaging-uv audit pyproject.toml, Dockerfile, and dist/ without modifying files`.

Inspect `pyproject.toml`, `src/<pkg>/py.typed`, `Dockerfile`, `.github/workflows/publish.yml`, and existing wheels read-only for `requires-python < 3.12`, missing `py.typed`, PEP 639 classifier conflicts, `--frozen` staleness risks in CI, missing `COPY LICENSE* ./` or `USER` in Dockerfiles, or `pkg-*` `ast-grep` hits without mutating files or publishing artifacts. Report `mutations=none`.

## Output contract

Return these verifiable items:

- Packaging, workspace, container, or release files created or updated (`pyproject.toml`, `src/<pkg>/py.typed`, `Dockerfile`, `.github/workflows/publish.yml`).
- Confirmation of `requires-python >= 3.12`, PEP 561 `py.typed`, PEP 639 `license` + `license-files`, PEP 735 `[dependency-groups]`, `--locked` CI sync, and `--no-sources` wheel builds.
- Exact `python3 -B -O` wheel audit and clean-venv smoke-test results (or `not checked` if unexecuted).
- Handoff to `py-security` for 4-step transitive SPDX & `uv.lock` hash policy verification before release.
