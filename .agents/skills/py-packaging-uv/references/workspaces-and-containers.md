# `uv` Workspaces, PEP 723/735 Composition & Hardened Containers

## 1. Multi-Package `[tool.uv.workspace]` & `[tool.uv.sources]`

Use a single root `uv.lock` across sibling workspace packages under `packages/*`, wiring local cross-package development dependencies via `[tool.uv.sources]` while keeping `[project.dependencies]` version-constrained for independent publication:

```toml
# Root pyproject.toml
[tool.uv]
exclude-newer = "7 days"

[tool.uv.workspace]
members = ["packages/*"]

[tool.uv.sources]
my-core = { workspace = true }
my-cli = { workspace = true }
```

Each workspace member declares its own `[build-system]`, `src/<member_pkg>/py.typed`, and published version bounds (`dependencies = ["my-core>=0.2.0,<0.3"]`). Always verify releaseability without local workspace overrides before tagging:

```bash
uv lock --check
uv sync --locked --all-packages --group dev
uv build --package my-core --no-sources
uv build --package my-cli --no-sources
uv export --locked --no-hashes --format requirements-txt > sbom-reqs.txt
```

- **Supply-chain cooldown (`exclude-newer`):** Set `[tool.uv] exclude-newer = "7 days"` (or an explicit RFC 3339 timestamp in reproducible CI snapshots) so newly uploaded compromised releases are excluded automatically.
- **Pin interpreter version:** Commit `.python-version` (`uv python pin 3.12` or `3.14t` for free-threaded lanes) so local developers and CI resolve identical minor runtimes.

## 2. PEP 735 Composable `[dependency-groups]` & PEP 723 Inline Scripts

Keep `[project.optional-dependencies]` exclusively for user-installable extras (`pip install my-pkg[postgres]`). Place non-published developer dependencies in PEP 735 `[dependency-groups]` and compose them cleanly with `include-group` (get canonical 2026 tool version floors from `py-quality-gates`):

```toml
[dependency-groups]
lint = ["ruff>=0.15", "radon>=6.0.1"]
typecheck = ["mypy>=2.2", "basedpyright>=1.39", "typing-extensions>=4.13"]
test = ["pytest>=9.0", "pytest-cov>=6.0", "hypothesis>=6.150", "jsonschema>=4.23"]
dev = [
  { include-group = "lint" },
  { include-group = "typecheck" },
  { include-group = "test" },
]
```

For standalone single-file operational scripts executed via `uv run --script tools/check_drift.py`, embed PEP 723 inline metadata directly at the top of the file (including `[tool.uv] exclude-newer`):

```python recipe tier=1 requires=3.12
# /// script
# requires-python = ">=3.12"
# dependencies = [
#   "httpx>=0.28,<1.0",
# ]
# [tool.uv]
# exclude-newer = "2026-04-01T00:00:00Z"
# ///
from __future__ import annotations

import sys


def main() -> int:
    sys.stdout.write("standalone pep-723 script ready\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

## 3. Hardened Non-Root `@sha256` Multi-Stage `Dockerfile`

Avoid four common Python container bugs:
1. **Missing `COPY LICENSE* ./`:** PEP 639 `license-files = ["LICENSE", "NOTICE*"]` causes `uv sync --locked --no-editable` to fail during build if license files are omitted from the builder stage.
2. **Running as `uid 0`:** Create and switch to an unprivileged `app` user before `ENTRYPOINT`.
3. **Unpinned floating base tags:** Pin both `uv` and `python:3.12-slim` images to immutable `@sha256:<64-hex-digest>` digests.
4. **CWD import hijacking:** Set `ENV PYTHONSAFEPATH=1` (`python -P`) alongside `PYTHONDONTWRITEBYTECODE=1` and `PYTHONUNBUFFERED=1`.

```dockerfile
# syntax=docker/dockerfile:1.7
FROM ghcr.io/astral-sh/uv:0.7.19@sha256:0000000000000000000000000000000000000000000000000000000000000000 AS uv-bin
FROM python:3.12-slim@sha256:1111111111111111111111111111111111111111111111111111111111111111 AS builder

COPY --from=uv-bin /uv /uvx /usr/local/bin/
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy

COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-install-project --no-dev

COPY README.md LICENSE* NOTICE* ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable

FROM python:3.12-slim@sha256:1111111111111111111111111111111111111111111111111111111111111111 AS runtime
RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --home-dir /nonexistent --shell /usr/sbin/nologin app

WORKDIR /app
COPY --from=builder --chown=app:app /app/.venv /app/.venv

ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONSAFEPATH=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

USER app:app
ENTRYPOINT ["my-tool"]
```

Replace the example all-zero/all-one SHA-256 digests with verified manifest digests from your registry before building (`docker buildx imagetools inspect`).

## 4. Clean-Slate Legacy Tool Prohibitions

| Legacy Artifact | Modern Replacement |
| --- | --- |
| `setup.py`, `setup.cfg`, `requirements*.txt`, `Pipfile`, Poetry `pyproject.toml` | PEP 621 `pyproject.toml` + `uv.lock` (`uv init --package`, `uv add`, `uv lock`) |
| `[project.optional-dependencies] dev` or `[tool.uv] dev-dependencies` | PEP 735 `[dependency-groups]` (`uv add --group dev ...`) |
| `pkg_resources`, `distutils`, `imp`, `sys.path.insert(...)` | `importlib.metadata`, `importlib.resources.files()`, declared workspace dependencies |
