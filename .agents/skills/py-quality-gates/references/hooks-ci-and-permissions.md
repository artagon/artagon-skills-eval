# `prek` / `pre-commit`, CI Matrices, Stop Hook & Scoped Permissions

## 1. `prek` & `pre-commit` (`repo: local` `uv run --locked`)

Prefer Rust-native **`prek`** (`j178/prek`, zero-Python-bootstrap `.pre-commit-config.yaml` runner: `prek install`, `prek run --all-files`) or `uv run --locked pre-commit` with `repo: local` hooks backed by `uv run --locked` so every hook executes against the exact locked `.venv` with zero network fetches or `mirrors-mypy` stub drift:

```yaml
repos:
  - repo: local
    hooks:
      - id: ruff-check
        name: ruff check
        entry: uv run --locked ruff check
        language: system
        types: [python]
      - id: ruff-format
        name: ruff format --check
        entry: uv run --locked ruff format --check
        language: system
        types: [python]
      - id: radon-cc
        name: radon cyclomatic complexity (<= B)
        entry: >-
          bash -c 'set -euo pipefail; dirs=(); [[ -d src ]] && dirs+=(src);
          for d in packages/*/src; do [[ -d "$d" ]] && dirs+=("$d"); done;
          [[ ${#dirs[@]} -gt 0 ]] || { echo "no src dirs" >&2; exit 1; };
          find "${dirs[@]}" -name "*.py" -print -quit | grep -q . || { echo "no .py files" >&2; exit 1; };
          out=$(uv run --locked radon cc -n C "${dirs[@]}") || exit $?;
          if [[ -n "$out" ]]; then printf "%s\n" "$out" >&2; exit 1; fi'
        language: system
        pass_filenames: false
        types: [python]
      - id: mypy
        name: mypy --strict
        entry: uv run --locked mypy
        language: system
        pass_filenames: false
        types: [python]
      - id: basedpyright
        name: basedpyright strict
        entry: uv run --locked basedpyright
        language: system
        pass_filenames: false
        types: [python]
      - id: import-linter
        name: import-linter FCIS contracts
        entry: uv run --locked lint-imports
        language: system
        pass_filenames: false
        types: [python]
      - id: ast-grep-test
        name: ast-grep rule unit tests
        entry: ast-grep test --config sgconfig.yml
        language: system
        pass_filenames: false
      - id: ast-grep-scan
        name: ast-grep structural scan
        entry: ast-grep scan --config sgconfig.yml
        language: system
        pass_filenames: false
        types: [python]
```

## 2. SHA-Pinned GitHub Actions Quality Matrix (`3.12`–`3.14` + `3.14t`)

Pin every GitHub Action to its verified 40-character commit SHA (`<PINNED_40_CHAR_SHA>`), lock dependencies with `uv sync --locked --group dev`, run `ast-grep test` + `scan`, and include a dedicated free-threaded `3.14t` lane with `PYTHON_GIL=0`:

```yaml
# .github/workflows/python-quality.yml
name: Python Quality Gates

on:
  pull_request:
  push:
    branches: [main]

permissions:
  contents: read

jobs:
  quality:
    runs-on: ubuntu-latest
    strategy:
      fail-fast: false
      matrix:
        python-version: ["3.12", "3.13", "3.14", "3.14t"]
    env:
      PYTHONDONTWRITEBYTECODE: "1"
      PYTEST_DISABLE_PLUGIN_AUTOLOAD: "1"
      PYTHON_GIL: ${{ matrix.python-version == '3.14t' && '0' || '1' }}
    steps:
      - uses: actions/checkout@<PINNED_40_CHAR_SHA> # v4.x
      - uses: astral-sh/setup-uv@<PINNED_40_CHAR_SHA> # v6.x
        with:
          python-version: ${{ matrix.python-version }}
      - run: uv sync --locked --group dev
      - run: uv run --locked ruff check src tests
      - run: uv run --locked ruff format --check src tests
      - name: Workspace-safe Radon complexity gate (<= B)
        shell: bash
        run: |
          set -euo pipefail
          dirs=()
          [[ -d src ]] && dirs+=(src)
          for d in packages/*/src; do [[ -d "$d" ]] && dirs+=("$d"); done
          [[ ${#dirs[@]} -gt 0 ]]
          find "${dirs[@]}" -name '*.py' -print -quit | grep -q .
          out=$(uv run --locked radon cc -n C "${dirs[@]}") || exit $?
          if [[ -n "$out" ]]; then printf '%s\n' "$out" >&2; exit 1; fi
      - run: uv run --locked mypy
      - run: uv run --locked basedpyright
      - run: uv run --locked lint-imports
      - run: uvx --from ast-grep-cli==0.51.0 ast-grep test --config sgconfig.yml
      - run: uvx --from ast-grep-cli==0.51.0 ast-grep scan --config sgconfig.yml
      - run: uv run --locked pytest -p pytest_cov -p hypothesispytest --import-mode=importlib --fail-on-skip -q
```

## 3. Claude Code Stop Hook (`scripts/lint_gate.py`)

`scripts/lint_gate.py` (`< 250` LOC, `CC <= 8`, strictly check-only — legacy `LINT_GATE_AUTOFIX` and `"decision": "approve"` are retired) runs once at turn end instead of noisy per-edit `PostToolUse` hooks.

> **Explicit user-request gate:** Installing `~/.claude/hooks/lint_gate.py` or editing `~/.claude/settings.json` modifies user-global host configuration. Execute setup commands **only** when the user explicitly requests global installation.

```bash
mkdir -p ~/.claude/hooks
ln -sf "/path/to/artagon-python/skills/py-quality-gates/scripts/lint_gate.py" ~/.claude/hooks/lint_gate.py
```

Register with host `"timeout": 180` (strictly above internal `DEFAULT_MAX_SECONDS = 150` and `MAX_ALLOWED_SECONDS = 170`):

```json
{
  "hooks": {
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "python3 -B ~/.claude/hooks/lint_gate.py",
            "timeout": 180
          }
        ]
      }
    ]
  }
}
```

### Mandatory Stop-Hook Safety Invariants

1. **Check-only & cache-free:** Passes `--no-fix --no-fix-only --no-cache` to `ruff check`, `--no-cache` to `ruff format --check`, and `--no-incremental --cache-dir=<os.devnull>` to `mypy` (never mutating `[tool.ruff] fix = true` checkouts).
2. **Project-scoped typing & config triggers:** Runs `ruff` on `./`-prefixed NUL-delimited Git paths (neutralizing `-` flags and `@` response files), and runs project-scoped `mypy` and `basedpyright` with zero file args whenever `.py`, `pyproject.toml`, or `pyrightconfig.json` files are dirty.
3. **Confinement & `shell=False` execution:** Pins discovery to `git rev-parse --show-toplevel` (stripping a single POSIX `\n` so trailing `\r` bytes survive), rejects symlink leaves/ancestors, non-regular files, and outside-root escapes, and executes `.venv/bin/<tool>` (or `PATH` / opt-in `uv run --offline --frozen --no-sync`) directly via `shell=False`. Run only inside trusted worktrees because checkers open repo files and configured plugins.
4. **Fail-closed protocol:** Validates `stop_hook_active` as a strict JSON boolean (`"false"` fails closed; literal `true` passes with empty stdout), captures the `< 180s` deadline before reading `stdin`, decodes subprocess output with UTF-8 `errors="replace"`, emits **empty stdout (`exit 0`)** on pass, and emits `{"decision": "block", "reason": ...}` on errors, missing/broken tools, exit `127`, signals, timeouts, or silent non-zero exits.

Anti-pattern caught by `gate-no-legacy-stop-hook-approve`:

```python antipattern rule=gate-no-legacy-stop-hook-approve
json.dump({"decision": "approve"}, sys.stdout)
```

## 4. Scoped `.claude/settings.local.json` Permissions

Pre-approve only narrow read-only gate commands inside trusted repositories (merge non-destructively with existing rules), and explicitly deny mutating, file-writing, and network-uploading flags (`--fix`, `--unsafe-fixes`, `-U`, `--update-all`, `--output`, `--basetemp`, `--junitxml`, `--junit-xml`, `--cov-report`, `--log-file`, `--pastebin`):

```json
{
  "permissions": {
    "allow": [
      "Bash(uv run --locked ruff check src tests)",
      "Bash(uv run --locked ruff format --check src tests)",
      "Bash(uv run --locked mypy)",
      "Bash(uv run --locked basedpyright)",
      "Bash(uv run --locked radon cc -n C src)",
      "Bash(uv run --locked pytest --import-mode=importlib --fail-on-skip *)",
      "Bash(uv run --locked lint-imports)",
      "Bash(ast-grep scan --config sgconfig.yml)",
      "Bash(ast-grep test --config sgconfig.yml)",
      "Bash(git status --short*)",
      "Bash(git diff --stat*)"
    ],
    "deny": [
      "Bash(*ruff check*--fix*)",
      "Bash(*ruff check*--unsafe-fixes*)",
      "Bash(*ast-grep*--update-all*)",
      "Bash(*ast-grep*-U*)",
      "Bash(*git diff*--output*)",
      "Bash(*pytest*--basetemp*)",
      "Bash(*pytest*--junitxml*)",
      "Bash(*pytest*--junit-xml*)",
      "Bash(*pytest*--cov-report*)",
      "Bash(*pytest*--log-file*)",
      "Bash(*pytest*--pastebin*)"
    ]
  }
}
```
