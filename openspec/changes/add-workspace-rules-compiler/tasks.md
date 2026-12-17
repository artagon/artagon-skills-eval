## Phase 1: Specification & Pure Domain (`rule-gen/v2`)

- [x] 2.1 Author OpenSpec Change 2 (`openspec/changes/add-workspace-rules-compiler/**`) with `workspace-rules-compiler` ADDED spec (all requirement bodies `<= 450` chars) and validate cleanly under OpenSpec `2.4.0`.
  - Proof: `make openspec-check` (`openspec validate --all --strict --json`: `2.4.0`, `9 passed, 0 failed, 0 warnings`, zero archive refusals).
  - Status: passed

- [x] 2.3 Implement pure `packages/artagon-agent-gen/src/artagon_agent_gen/domain/templates/codex_execpolicy.py` (`RuleSlug`, `CodexPrefixRule`, `shlex.join` renderer, `CodexExecPolicyBundle`) with unit and Hypothesis property tests before Task `2.2`.
  - Proof: `pytest packages/artagon-agent-gen/tests/test_codex_execpolicy.py packages/artagon-agent-gen/tests/test_v21_templates_domain.py packages/artagon-agent-gen/tests/test_module_budgets.py --fail-on-skip` (`74 passed`), `-m property` (`1 passed`), `make check REQUIRE_CODEX=1` (`exit 0`, including `lint-imports` 13/13, `mypy`, `basedpyright`, `radon`, `ast-grep`).
  - Status: passed

- [x] 2.2 Implement pure `packages/artagon-agent-gen/src/artagon_agent_gen/domain/templates/workspace_rules.py` (`WorkspaceRuleBundle`, `WorkspaceRulePolicy`, discriminated `ClaudeActivation`/`AgyActivation`, `FileBody`, renderers, and pre-write validators) with unit, property, and schema tests.
  - Proof: `pytest packages/artagon-agent-gen/tests/test_workspace_rules_domain.py packages/artagon-agent-gen/tests/test_codex_execpolicy.py packages/artagon-agent-gen/tests/test_v21_templates_domain.py packages/artagon-agent-gen/tests/test_module_budgets.py --fail-on-skip` (`83 passed`), `-m property` (`2 passed`), `make security` (`0 Medium/High`), `make check REQUIRE_CODEX=1` (`exit 0`).
  - Status: passed

## Phase 2: Confined Transactional Shell, Codex Engine & CLI (Checkpoint E)

- [x] 2.4 Implement `shell/loaders/rules.py` (`_StrictSafeLoader`), confined transactional dirfd/WAL compiler and staged Codex engine under `shell/templates/`, and lazy `cli/commands/rules.py` wired into `cli/app.py` (keeping `2.1.0` until Task `2.6`), with full crash-injection, creator-takeover, confidential drift redaction, Codex engine, and zero-regression tests.
  - Proof: `make agent-gen-test` (`1193 passed`, fresh-JSON pure branch ratio `85.42% >= 85.00%`); `make test-rust-e2e` (`5 passed`); `make check REQUIRE_CODEX=1` (`exit 0`, 13/13 import contracts, zero Radon C, `mypy`/`basedpyright`/`ast-grep`/`bandit` clean); `agent-gen --version` (`2.1.0`) & `agent-gen rules --help`; `nix build .#checks.aarch64-darwin.offline --no-link` (`exit 0`).
  - Status: passed

## Phase 3: Authoring Shadow-Run, `2.2.0` Cutover & Legacy Retirement (Checkpoint F)

- [x] 2.5 Author `authoring/rules/{bundle.yaml,policy.yaml,bodies/*.md}`, `tests/test_repo_rule_invariants.py` (mapped old-vs-new negative parity matrix), reviewed formatting-only native rule edits before shadow-run wiring, and shadow-run checks in `Makefile`, `make/targets.yaml`, and `.github/workflows/ci.yml`.
  - Proof: Formatting-only `.codex/rules/*.rules` `shlex.join` normalization landed first (`64552c1`); `pytest tests/test_repo_rule_invariants.py --fail-on-skip` (`11 passed` across pinned policy, anti-self-weakening, and mapped old-vs-new negative parity matrix); `make check REQUIRE_CODEX=1` (`exit 0`, both legacy and `agent-gen rules check --codex-engine --require-codex` passing with zero drift); `actionlint .github/workflows/ci.yml` (`exit 0`).
  - Status: passed

- [x] 2.6 Cut over `.claude/rules/**`, `.agents/rules/**`, `.codex/rules/**` via idempotent `agent-gen rules compile`, land atomic `2.2.0` bump (`pyproject.toml`, `__init__.py`, `CLI_VERSION`, `uv.lock`, `flake.nix`, `nix/locked-versions.json`) in the same commit as `.github/workflows/release.yml`'s SHA-256-pinned offline `verify-codex-rules` gate, and verify wheel + Nix + full gate.
  - Proof: Double `agent-gen rules compile` produced `0 written, 18 unchanged` and clean `git status` (`AGENTS.md` untouched); wheel `artagon_agent_gen-2.2.0-py3-none-any.whl` and Nix `./result-agent-gen/bin/agent-gen --version` both report `2.2.0`; `actionlint .github/workflows/release.yml` exit `0`; `test_release_versions.py` verifies intermediate `<2.2.0` refusal and `verify-codex-rules` SHA-256 `0509630f...` gate; `nix build .#checks.aarch64-darwin.offline --no-link` exit `0`; `make gate REQUIRE_CODEX=1` exit `0` (`3663 passed`, `90.54%` total coverage).
  - Status: passed

- [x] 2.7 Retire ONLY `--check rules` from `scripts/check_repo_rules.py` (retaining `--check loc`), delete `scripts/check_codex_rules.py`, update `check_diff.py`, `Makefile`, `make/targets.yaml`, `ci.yml`, `.pre-commit-config.yaml`, `pyproject.toml`, and tests, promote `workspace-rules-compiler` spec to `openspec/specs/`, and complete change evidence/review/verification artifacts.
  - Proof: `scripts/check_codex_rules.py` deleted; `scripts/check_repo_rules.py --check loc` passes (`0 issues`) while `--check rules` fails closed (`exit 2`); `openspec/specs/workspace-rules-compiler/spec.md` promoted with `make openspec-check` (`2.4.0`, `10 passed, 0 failed, 0 warnings`, zero archive refusals); `actionlint` exit `0`; `make check-diff` exit `0`; `make gate REQUIRE_CODEX=1` exit `0` (`3660 passed`, `90.54%` total coverage).
  - Status: passed
