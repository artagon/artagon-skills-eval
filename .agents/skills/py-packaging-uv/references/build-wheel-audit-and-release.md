# Build Backends, Wheel Audits, Package Data & OIDC + PEP 740 Releases

## 1. Backend Configurations (`uv_build`, `hatchling` + `hatch-vcs`, `maturin`)

Use `uv_build` by default for pure-Python `src/` packages (`SKILL.md §2`). When dynamic Git-tag versioning is required, switch to `hatchling` + `hatch-vcs`:

```toml
[build-system]
requires = ["hatchling>=1.27", "hatch-vcs>=0.4"]
build-backend = "hatchling.build"

[project]
name = "my-package"
dynamic = ["version"]
requires-python = ">=3.12"
license = "Apache-2.0 AND MIT"
license-files = ["LICENSE", "NOTICE*"]

[tool.hatch.version]
source = "vcs"

[tool.hatch.build.targets.wheel]
packages = ["src/my_package"]
```

For Rust/PyO3 extensions, configure `maturin` (`requires = ["maturin>=1.8,<2.0"]`, `build-backend = "maturin"`, `[tool.maturin] python-source = "python"`) and pair with `cibuildwheel` for multi-platform wheels.

## 2. Explicit `__all__`, Package Data & Entry-Point Discovery

Expose a clean public API in `src/<pkg>/__init__.py` using absolute imports and explicit `__all__` (`pkg-no-wildcard-or-relative-imports`), load bundled templates or schemas with `importlib.resources.files()` (never legacy `pkg_resources` or `importlib.resources.read_text`, caught by `pkg-no-legacy-packaging-imports`), and load `[project.entry-points]` plugins lazily inside functions (`pkg-no-import-time-side-effects`):

```python recipe tier=1 requires=3.12
from __future__ import annotations

from importlib.metadata import entry_points
from importlib.resources import files


def load_bundled_schema(package: str, rel_path: str) -> str:
    """Read a UTF-8 package data file via Traversable files()."""
    return files(package).joinpath(rel_path).read_text(encoding="utf-8")


def list_registered_plugins(group: str) -> tuple[str, ...]:
    """Return sorted plugin entry-point names lazily at runtime."""
    return tuple(sorted(ep.name for ep in entry_points(group=group)))
```

Anti-pattern caught by `pkg-no-legacy-packaging-imports`:

```python antipattern rule=pkg-no-legacy-packaging-imports
import pkg_resources as pr
```

Anti-pattern caught by `pkg-no-sys-path-mutation`:

```python antipattern rule=pkg-no-sys-path-mutation
import sys
sys.path.insert(0, "../core/src")
```

## 3. `PYTHONOPTIMIZE=1`-Safe Wheel Verification & Clean-Venv Smoke Test

Never gate wheel integrity with Python `assert` statements (`python -O` / `PYTHONOPTIMIZE=1` strips every `assert` silently!). Use the bundled zero-`assert` verifier `assets/verify_wheel.py`, which checks:

1. Exactly one `.whl` and one `<dist>.dist-info/METADATA`.
2. Non-empty PEP 639 `License-Expression` and `License-File` headers.
3. Every declared license file exists as a non-empty regular file inside `<dist>.dist-info/licenses/` with zero absolute or `..` path segments.
4. Package-root PEP 561 `py.typed` exists strictly at `<pkg>/py.typed` or `<dist>.data/(purelib|platlib)/<pkg>/py.typed` (not a directory or stray docs file).

Execute both the archive audit and an isolated wheel-install smoke test before publishing:

```bash
rm -rf dist/
SOURCE_DATE_EPOCH=$(git log -1 --pretty=%ct) uv build --package my-package --no-sources
python3 -B -O skills/py-packaging-uv/assets/verify_wheel.py dist/*.whl
uv run --isolated --no-project --with dist/*.whl python -B -P -m my_package --help
```

Before releasing, hand off to `py-security` for the 4-step transitive SPDX boolean license policy audit, `uv.lock` sdist/wheel SHA-256 verification, and `PROVENANCE.json` check.

## 4. SHA-Pinned OIDC + PEP 740 Digital Attestations Publish Workflow

Publish exclusively via PyPI Trusted Publishing (`id-token: write`) with PEP 740 Digital Attestations (`attestations: true`) and GitHub SLSA build provenance (`actions/attest-build-provenance` with `attestations: write`) — never store long-lived PyPI tokens in secrets. Pin every GitHub Action to its verified 40-character commit SHA before enabling:

```yaml
# .github/workflows/publish.yml
name: Publish Distribution

on:
  release:
    types: [published]

permissions:
  contents: read

jobs:
  build:
    runs-on: ubuntu-latest
    permissions:
      contents: read
      id-token: write
      attestations: write
    steps:
      - uses: actions/checkout@<PINNED_40_CHAR_SHA> # v4.x
      - uses: astral-sh/setup-uv@<PINNED_40_CHAR_SHA> # v6.x
      - name: Build deterministic distributions without workspace sources
        run: |
          SOURCE_DATE_EPOCH=$(git log -1 --pretty=%ct) \
            uv build --package my-package --no-sources
      - name: Verify PEP 639 metadata and PEP 561 py.typed under -O
        run: python3 -B -O scripts/verify_wheel.py dist/*.whl
      - name: Generate GitHub SLSA build provenance attestation
        uses: actions/attest-build-provenance@<PINNED_40_CHAR_SHA> # v2.x
        with:
          subject-path: "dist/*"
      - uses: actions/upload-artifact@<PINNED_40_CHAR_SHA> # v4.x
        with:
          name: release-dists
          path: dist/

  publish:
    needs: build
    runs-on: ubuntu-latest
    environment:
      name: pypi
      url: https://pypi.org/p/my-package
    permissions:
      id-token: write
    steps:
      - uses: actions/download-artifact@<PINNED_40_CHAR_SHA> # v4.x
        with:
          name: release-dists
          path: dist/
      - uses: pypa/gh-action-pypi-publish@<PINNED_40_CHAR_SHA> # release/v1
        with:
          attestations: true
```

Replace every `<PINNED_40_CHAR_SHA>` token with the verified commit hash of the target action release before committing.
