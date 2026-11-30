---
name: py-review
description: "Reviews and audits an existing Python diff, pull request, or branch to deliver a severity-ranked verdict in read-only mode without running tests. Use when auditing changed .py files, running G1-G5 review gates and portable ast-grep rule packs, triaging Critical/Major/Minor findings with line citations, applying re-review convergence rules, screening false-positive style nits, or executing an explicit --full or --parallel repository code review. Do not use for writing test suites (py-testing), configuring pyproject or git hooks (py-quality-gates), or authoring code refactors and upgrades (py-craft-refactor)."
license: Apache-2.0 AND MIT
compatibility: 'Requires Python 3.12+, git, ast-grep, and configured project linters (ruff, mypy, basedpyright, radon, lint-imports). Optional ripwire for call-graph blast radius with rg or git grep fallback.'
metadata:
  owner: artagon
  version: "3.0.0"
---

# Unified Read-Only Python Code Review

Skill marker: `artagon-python/py-review/v3`.

Deliver an evidence-backed, single-pass, severity-ranked verdict on an existing Python `3.12`–`3.14+` diff, pull request, or branch. Default execution is strictly **read-only (`mutations=none`)**, **diff-scoped**, **single-agent**, and executes **zero tests** (`pytest` never runs during review).

## Mode Contract & Implicit-Run Guard

| Mode | Activation Rule | Scope & Tooling Behavior |
| --- | --- | --- |
| **Default (PR / branch diff)** | Any review, audit, or verdict request without explicit escalation tokens | Single-agent, read-only, diff-scoped changed `.py` files and changed lines only; `--no-sync` / `--no-cache` / `--cache-dir=/dev/null`; **zero test execution** |
| **`--full`** | **Explicit user token or explicit full-repository audit request ONLY** | Scans full target directory (disables `--diff-lines` filtering in Stage 2); still read-only with zero test execution |
| **`--parallel`** | **Explicit user token or explicit parallel-lens request ONLY** | Dispatches one read-only reviewer per detected installed domain lens after Stage 3, then merges through Gate G4 |

Never auto-escalate from default diff mode to `--full` or `--parallel`, and never edit source files or run `pytest` as part of a review.

## Owned References & Tier-0 Stdlib Scripts

| Asset | Purpose |
| --- | --- |
| [Verification Protocol](references/verification-protocol.md) | 4 Hard Evidence Gates, `ast-grep` severity map, valid idioms, severity rubric, and re-review convergence |
| [diff_scope.py](scripts/diff_scope.py) | Hardened R1–R4 Git diff file + changed-line resolver (`symbolic-ref` exit `1` vs non-`1`, NUL-safe `-z`) |
| [static_gates.py](scripts/static_gates.py) | Read-only Stage 1 runner (`--no-fix`, `--no-cache`, `/dev/null` mypy cache, R4-M-01 fail-closed `run_radon_gate` / `--check-radon-only`) |
| [run_rule_packs.py](scripts/run_rule_packs.py) | Portable Stage 2 `ast-grep` runner across native plugin, APM/mirror, and standalone shapes with `N/18` telemetry |
| [_review_util.py](scripts/_review_util.py) & [_pack_util.py](scripts/_pack_util.py) | Shared Tier-0 stdlib helper modules loaded by `static_gates.py` and `run_rule_packs.py` (`<= 300` LOC each) |
| [ast-grep sgconfig.yml](assets/ast-grep/sgconfig.yml) | Bundled `3`-rule `rev-*` structural rule pack |

## Hard Gates (Execute in Strict Order)

| Gate | Objective Pass Condition |
| --- | --- |
| **G1 — Diff scope** | Stage 1 enumerated changed `.py` files via `scripts/diff_scope.py` (if empty in default mode, report `"0 Python files changed"` and stop without inventing findings). |
| **G2 — Read-only static & `ast-grep` gates** | Configured tools (`ruff`, `mypy`, `basedpyright`, fail-closed `radon`, `lint-imports`) and portable `scripts/run_rule_packs.py` executed with explicit `rule packs executed: N/18` telemetry. Never contradict passing linter rules manually. |
| **G3 — Blast radius & installed lenses** | Stage 3 checked callers via optional `ripwire` (falling back to `rg` / `git grep`), and Stage 4 loaded [Verification Protocol](references/verification-protocol.md) plus every matched installed domain lens (reporting `lens not installed` cleanly when absent). |
| **G4 — Per-issue verification** | Every candidate finding (including `ast-grep` hits) passed all four evidence gates in [Verification Protocol](references/verification-protocol.md). |
| **G5 — Single-pass verdict** | Findings are numbered `1..N` with `[FILE:LINE]`, net-new architecture/dependency suggestions are `Informational`, and `Verdict` blocks **only** on `Critical` and `Major` items. |

## Stage 1: Diff Scope & Read-Only Static Gates (Gates G1–G2a)

Resolve the skill directory (`SKILL_DIR`) relative to the repository root (or an explicit installed path) and run the Tier-0 stdlib helpers without creating bytecode (`-B`), caches, or edits. Persist the Stage 1 diff payload in a unique temporary file created with `mktemp`, validate its JSON schema before parsing, and export `DIFF_JSON` so Stages 2 and 4 can reload `repo_root` and `changed_files` in separate shell invocations without re-running `diff_scope.py`:

```bash
set -euo pipefail
if [[ -z "${SKILL_DIR:-}" ]]; then
  repo_top=$(git rev-parse --show-toplevel 2>/dev/null || true)
  SKILL_DIR="${repo_top:+${repo_top}/plugins/artagon-python/skills/py-review}"
fi
[[ -n "${SKILL_DIR:-}" && -d "${SKILL_DIR}/scripts" ]] || {
  printf 'ERROR: set SKILL_DIR to the installed py-review skill path\n' >&2
  exit 2
}
TARGET="${1:-.}"
DIFF_JSON=$(mktemp "${TMPDIR:-/tmp}/py-review-diff.XXXXXXXX")
trap 'rm -f -- "$DIFF_JSON"' ERR

python3 -B "${SKILL_DIR}/scripts/diff_scope.py" \
  --target "$TARGET" \
  --format json >"$DIFF_JSON"

jq -e 'type == "object" and (.repo_root | type == "string" and length > 0) and (.changed_files | type == "array" and all(.[]; type == "string"))' \
  "$DIFF_JSON" >/dev/null || {
  rm -f -- "$DIFF_JSON"
  printf 'ERROR: invalid DIFF_JSON\n' >&2
  exit 2
}

repo_root=$(jq -r '.repo_root' "$DIFF_JSON")
changed_files=()
while IFS= read -r -d '' path; do
  changed_files+=("$path")
done < <(jq -j '.changed_files[] | . + "\u0000"' "$DIFF_JSON")

if (( ${#changed_files[@]} == 0 )); then
  printf '0 Python files changed\n'
  trap - ERR
  rm -f -- "$DIFF_JSON"
  exit 0
fi

trap - ERR
printf 'export DIFF_JSON=%q\n' "$DIFF_JSON"

# Runs ruff --no-fix --no-cache, mypy --no-incremental --cache-dir=/dev/null,
# basedpyright, fail-closed radon, and lint-imports --no-cache (zero pytest).
python3 -B "${SKILL_DIR}/scripts/static_gates.py" \
  --project-root "$repo_root" \
  --diff-json "$DIFF_JSON" \
  --format text \
  -- "${changed_files[@]}"
```

**Trusted-checkout boundary for Stage 1 static gates:** Stage 1 static gates execute **only on trusted checkouts** (project `.venv/bin/<tool>` executables and linter configs can execute local code). The `mypy` config guard in `scripts/static_gates.py` is **defense in depth**, not an untrusted-PR sandbox: it inspects both `plugins` and `python_executable` across `mypy.ini`, `.mypy.ini`, `pyproject.toml`, and `setup.cfg` walking parent directories up to the Git root (or to the filesystem root outside a Git repository), pins `--config-file <path>` when resolved, and checks `--diff-json` changes. When untrusted `mypy` options are present or modified, it skips `mypy` with `skipped_untrusted_plugins`, reports `degraded: true` in both text and JSON output, and exits **`2`**. Pass `--allow-untrusted-plugins` **only** when auditing a trusted local checkout where those `mypy` options are intended to run.

`scripts/static_gates.py` resolves tools in `.venv`/`venv` -> **opt-in** offline frozen `uv run --offline --frozen --no-sync` (disabled by default so neither `static_gates.py` nor `lint_gate.py` silently creates `.venv` or invokes ambient `uv run`; enable explicitly via `--use-uv-run` / `STATIC_GATES_USE_UV_RUN=1`, matching `LINT_GATE_USE_UV_RUN=1`) -> `PATH` order, exits non-zero (`exit 2`, `degraded: true`) whenever zero gates run or any gate is skipped/degraded, validates `pyproject.toml` dependency tables (`[project].dependencies`, `[project.optional-dependencies]`, `[dependency-groups]`, `[tool.uv].dev-dependencies`) fail-closed (`exit 2`), and passes `--no-cache` to `lint-imports`.

## Stage 2: Portable `ast-grep` Rule Pack Scan (Gate G2b)

Run `scripts/run_rule_packs.py` from `repo_root` with either explicit `--diff-lines "$DIFF_JSON"` (default PR review) or explicit `--full` (only on explicit full-repository audit requests) to discover the native plugin `sgconfig.yml` or sibling `py-*/assets/ast-grep/sgconfig.yml` packs:

```bash
set -euo pipefail
: "${DIFF_JSON:?export DIFF_JSON from Stage 1}"
jq -e 'type == "object" and (.repo_root | type == "string" and length > 0) and (.changed_files | type == "array" and all(.[]; type == "string"))' \
  "$DIFF_JSON" >/dev/null || { printf 'ERROR: invalid DIFF_JSON\n' >&2; exit 2; }

if [[ -z "${SKILL_DIR:-}" ]]; then
  repo_top=$(git rev-parse --show-toplevel 2>/dev/null || true)
  SKILL_DIR="${repo_top:+${repo_top}/plugins/artagon-python/skills/py-review}"
fi
[[ -n "${SKILL_DIR:-}" && -d "${SKILL_DIR}/scripts" ]] || {
  printf 'ERROR: set SKILL_DIR to the installed py-review skill path\n' >&2
  exit 2
}

repo_root=$(jq -r '.repo_root' "$DIFF_JSON")
changed_files=()
while IFS= read -r -d '' path; do
  changed_files+=("$path")
done < <(jq -j '.changed_files[] | . + "\u0000"' "$DIFF_JSON")
if (( ${#changed_files[@]} == 0 )); then
  exit 0
fi

# Default diff-scoped mode (replace --diff-lines with --full ONLY on explicit full-repo request):
python3 -B "${SKILL_DIR}/scripts/run_rule_packs.py" \
  --cwd "$repo_root" \
  --diff-lines "$DIFF_JSON" \
  --format text \
  -- "${changed_files[@]}"
```

Always include the script's degraded-mode telemetry in the Review Summary:
- `rule packs executed: N/18` (and list missing packs whenever `N < 18`).
- Missing domain lenses (`<lens> (lens not installed)` whenever absent in partial installs).
- Map `ast-grep` severities (`error` -> `Critical` for `sec-*` / `Major` otherwise; `warning` -> `Minor`; `info`/`hint` -> `Informational`) and still verify every finding through Gate G4.

### Bundled `rev-*` Rules (`3` Rules)

| Rule ID | Severity | Scope & Purpose |
| --- | --- | --- |
| `rev-no-assert-in-production` | `error` | Bans `assert` statements in production code (stripped under `python -O`) |
| `rev-no-leftover-debugger` | `error` | Bans `breakpoint()`, `set_trace()`, `pdb`/`ipdb`/`pudb`, and `debugpy` hooks |
| `rev-no-naive-datetime-now` | `error` | Bans naive `datetime.now()` / `utcnow()` / `utcfromtimestamp()`; **ignores `**/domain/**`** to avoid overlapping `arch-no-ambient-clock-uuid-in-domain` |

```python antipattern rule=rev-no-leftover-debugger
def inspect_order(order_id: str) -> str:
    breakpoint()
    return order_id
```

## Stage 3: Blast-Radius Verification (Gate G3a)

Before claiming any symbol is unused, orphaned, or breaks a caller contract, check workspace references using optional `ripwire` with guaranteed `rg` / `git grep` fallback:

```bash
set -euo pipefail
symbol="${1:-target_symbol}"
if command -v ripwire >/dev/null 2>&1; then
  ripwire . --callers="$symbol"
  ripwire . --uses="$symbol"
elif command -v rg >/dev/null 2>&1; then
  rg -n -- "\\b${symbol}\\b" src tests pyproject.toml
else
  git grep -n -E -- "\\b${symbol}\\b" -- src tests pyproject.toml
fi
```

## Stage 4: Conditional Domain Lenses & Verdict (Gates G3b–G5)

Reload `repo_root` and `changed_files` from `$DIFF_JSON`, detect active surfaces on the changed file array without unparseable placeholders, remove the temporary `$DIFF_JSON` file, and load only matched installed lenses alongside [Verification Protocol](references/verification-protocol.md):

```bash
set -euo pipefail
: "${DIFF_JSON:?export DIFF_JSON from Stage 1}"
jq -e 'type == "object" and (.repo_root | type == "string" and length > 0) and (.changed_files | type == "array" and all(.[]; type == "string"))' \
  "$DIFF_JSON" >/dev/null || { printf 'ERROR: invalid DIFF_JSON\n' >&2; exit 2; }

repo_root=$(jq -r '.repo_root' "$DIFF_JSON")
changed_files=()
while IFS= read -r -d '' path; do
  changed_files+=("${repo_root}/${path}")
done < <(jq -j '.changed_files[] | . + "\u0000"' "$DIFF_JSON")
if (( ${#changed_files[@]} == 0 )); then
  rm -f "$DIFF_JSON"
  exit 0
fi

detect_surface() {
  local pattern="$1"
  shift
  if (( $# == 0 )); then
    return 0
  fi
  if command -v rg >/dev/null 2>&1; then
    rg -l -- "$pattern" "$@" || true
  else
    git -C "$repo_root" grep -l -E -- "$pattern" -- "$@" || true
  fi
}

detect_surface 'from fastapi|import fastapi' "${changed_files[@]}"
detect_surface 'from sqlalchemy|import sqlalchemy|psycopg|asyncpg|FOR UPDATE' "${changed_files[@]}"
detect_surface 'asyncio\.|anyio|TaskGroup|CircuitBreaker|ExitStack' "${changed_files[@]}"
detect_surface 'subprocess|O_NOFOLLOW|SecretVault|SealedSecret|sql' "${changed_files[@]}"
rm -f "$DIFF_JSON"
```

| Surface Detected in Diff | Domain Review Lens | When Absent |
| --- | --- | --- |
| FastAPI / Starlette routes, DTOs, middleware | `py-fastapi` (`references/review-lens.md`) | Record `py-fastapi: lens not installed` |
| SQLAlchemy 2.0, Alembic, PostgreSQL SQL/locks | `py-persistence` (`references/alembic-migrations-and-review.md`) | Record `py-persistence: lens not installed` |
| `tests/`, `test_*.py`, `*_test.py`, `conftest.py` | `py-testing` (`references/test-review-lens.md`) | Record `py-testing: lens not installed` |
| Async tasks, queues, retries, resource lifecycles | `py-concurrency` | Record `py-concurrency: lens not installed` |
| Subprocesses, filesystem confinement, secrets, SQLi | `py-security` | Record `py-security: lens not installed` |

## Output Contract

```markdown
## Review Summary
- Scope: <diff files / --full target>, mode: <default diff | explicit --full | explicit --parallel>, mutations=none, tests_executed=false
- Static gates: <ruff / mypy / basedpyright / radon / lint-imports results>
- Rule packs executed: <N/18> (missing packs: <list or none>)
- Domain lenses: <loaded list; missing marked 'lens not installed'>

## Issues
### Critical (Blocking)
1. [FILE:LINE] ISSUE_TITLE
   - Issue: Verified defect in full-unit context
   - Why: Security, data corruption, crash, or breaking contract
   - Fix: Minimal Python 3.12+ fix
### Major (Should Fix)
### Minor (Nice to Have)
### Informational (Non-Blocking)

## Good Patterns
- [FILE:LINE] Pattern worth preserving

## Verdict
Ready: Yes | No | With fixes 1-N (Critical/Major only; Minor/Informational do not block)
Rationale: <1-2 sentences>
```

## Harmless invocation

Example: `py-review inspect the current branch diff under src/`.

Run `scripts/diff_scope.py`, `scripts/static_gates.py`, and `scripts/run_rule_packs.py --diff-lines`, detect active domain lenses, filter every candidate through [Verification Protocol](references/verification-protocol.md), and deliver a severity-ranked verdict without editing files or running `pytest`. Report `mutations=none`.
