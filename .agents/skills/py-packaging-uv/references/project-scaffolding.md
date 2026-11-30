# Project Scaffolding Manifest (Single-Owner File Map)

This manifest owns directory layout, `uv` initialization commands, minimal `[build-system]`/`[project]` headers, and the file-to-owner skill map for Python `3.12+` archetypes (`library`, `cli`, `fastapi`, or `workspace`). Do not copy sibling module code or `[tool.*]` configs here — load each owning skill directly when implementing a file. (Django is out of scope for `artagon-python` `v3.0.0`.)

## 1. Initialize with `uv`

```bash
# Single-package library, CLI, or FastAPI service:
uv init --package --build-backend uv --python 3.12 my-project
cd my-project
uv python pin 3.12

# Archetype runtime dependencies (add only what the package needs):
# Library (Tier 1):
uv add "pydantic>=2.12,<3.0"
# CLI archetype:
uv add "pydantic>=2.12,<3.0" "typer>=0.15" "rich>=13.9"
# FastAPI + SQLAlchemy archetype:
uv add "pydantic>=2.12,<3.0" "pydantic-settings>=2.8" "fastapi>=0.115" "uvicorn[standard]>=0.34" "sqlalchemy[asyncio]>=2.0" "psycopg[binary,pool]>=3.2"
```

## 2. Canonical Directory Trees

### Single-Package `src/` Tree

```text
my-project/
├── pyproject.toml               # Header here; [dependency-groups] & [tool.*] from py-quality-gates
├── uv.lock
├── .python-version
├── README.md
├── LICENSE
├── NOTICE
├── .env.example
├── .pre-commit-config.yaml
├── sgconfig.yml
├── src/
│   └── my_project/
│       ├── __init__.py          # Explicit __all__ facade (absolute imports only)
│       ├── py.typed             # Empty PEP 561 marker
│       ├── bootstrap.py         # Composition Root building AppContext
│       ├── config.py            # Frozen pydantic-settings + prefix guard
│       ├── domain/              # Pure frozen ADTs, errors, rules (zero I/O)
│       │   ├── __init__.py
│       │   ├── errors.py
│       │   └── models.py
│       ├── ports/               # PEP 695 Effect Protocol interfaces + AppContext type
│       │   ├── __init__.py
│       │   └── storage.py
│       ├── shell/               # Imperative adapters (persistence, HTTP, subprocess, FS)
│       │   ├── __init__.py
│       │   └── persistence/
│       ├── cli/                 # Typer + Rich dual-channel shell (CLI archetype)
│       │   ├── __init__.py
│       │   └── app.py
│       ├── api/                 # FastAPI lifespan, DTOs, routes (FastAPI archetype)
│       │   ├── __init__.py
│       │   └── app.py
│       └── shims/               # Optional Tier-0 <50 ms stdlib hot-path shims
└── tests/
    ├── conftest.py              # StashKey --fail-on-skip + Hypothesis profiles
    ├── test_domain_properties.py
    └── test_contracts.py
```

### Multi-Package `uv` Workspace Tree

```text
my-workspace/
├── pyproject.toml               # [tool.uv.workspace], [tool.uv.sources], shared [tool.*]
├── uv.lock
├── .python-version
├── packages/
│   ├── my-core/
│   │   ├── pyproject.toml
│   │   └── src/my_core/{__init__.py,py.typed,domain/,ports/}
│   ├── my-adapter-db/
│   │   ├── pyproject.toml
│   │   └── src/my_adapter_db/{__init__.py,py.typed,persistence/}
│   └── my-cli/
│       ├── pyproject.toml
│       └── src/my_cli/{__init__.py,py.typed,bootstrap.py,app.py}
└── tests/
    └── conftest.py
```

## 3. Minimal `[build-system]` & `[project]` Header

```toml
[build-system]
requires = ["uv_build>=0.7.19,<0.12.0"]
build-backend = "uv_build"

[project]
name = "my-project"
version = "0.1.0"
description = "Typed Python 3.12+ package."
readme = "README.md"
requires-python = ">=3.12"
license = "MIT"  # Replace with your project's PEP 639 SPDX license expression
license-files = ["LICENSE*"]  # Add "NOTICE*" when Apache-2.0 notices apply
dependencies = ["pydantic>=2.12,<3.0"]

# Add [project.scripts] for CLI archetypes; append canonical [dependency-groups]
# and Tier 0-3 [tool.*] blocks from py-quality-gates.
```

## 4. File-to-Owner Skill Manifest

Load the sole owning skill for each scaffolded surface instead of hand-rolling competing templates:

| Scaffold File / Surface | Sole Owner Skill |
| --- | --- |
| `pyproject.toml` `[build-system]`, `[project]`, `[tool.uv.workspace]`, `Dockerfile`, `publish.yml` | `py-packaging-uv` |
| `pyproject.toml` `[dependency-groups]` floors, `[tool.ruff/mypy/basedpyright/ty/pytest/coverage/mutmut/importlinter]`, `.pre-commit-config.yaml`, `sgconfig.yml`, CI quality workflow | `py-quality-gates` |
| `src/<pkg>/domain/models.py` (`FrozenModel`, `FrozenMap`/`PersistentMap`, discriminated ADTs) | `py-pydantic-adts` |
| `src/<pkg>/domain/errors.py` (railway `Ok`/`Err`, `DomainError`, `OkEnvelope`/`ErrEnvelope`, `public_validation_errors`) | `py-errors` |
| `src/<pkg>/ports/*.py` (PEP 695 Effect `Protocol` ports, `AppContext` type, FCIS layer rules) | `py-functional-arch` |
| `src/<pkg>/config.py` & `src/<pkg>/bootstrap.py` (frozen `pydantic-settings`, env typo guard, Composition Root) | `py-config` |
| `src/<pkg>/cli/app.py` & `src/<pkg>/shims/` (Typer + Rich dual-channel CLI, Tier-0 `<50 ms` shims) | `py-cli` |
| `src/<pkg>/api/app.py` (FastAPI `lifespan`, WireDTO seam, RFC 9457, JWT auth) | `py-fastapi` |
| `src/<pkg>/shell/persistence/` (SQLAlchemy 2.0 `DeclarativeBase`, `AsyncUnitOfWorkPort`, Alembic) | `py-persistence` |
| Secret sealing (`SealedSecret`, `RedactedStr`, `ConfinedRoot`, SPDX audit) | `py-security` |
| `structlog` stderr pipeline, `ProcessorFormatter`, Prometheus, OpenTelemetry | `py-observability` |
| `tests/conftest.py`, Hypothesis strategies, Port Contract Suites, `mutmut>=3.3.0` | `py-testing` |
