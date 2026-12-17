## Phase 1: Foundations (Nix, Release Gate, AST Rules)

- [x] 1.1 Update `flake.nix` (`typer 0.29.2`, `skilloptPython` w/ `markdown-it-py 3.0.0`), `nix/locked-versions.json` (dual closures + Rust tool pins), `tests/packaging/test_version_bounds.py`, and add version-aware 4-graph `scripts/run_cargo_deny.py` + `tests/test_run_cargo_deny.py` with clean-export pre-B Rust spike.
  - Proof: `nix build .#checks.aarch64-darwin.offline --no-link` passed (single `markdown-it-py` asserted in both `evalPythonEnv` `4.0.0` and `skilloptPythonEnv` `3.0.0`); `pytest tests/packaging tests/test_run_cargo_deny.py --fail-on-skip` (`108 passed`); clean-export scratch spike passed `cargo +1.89.0 test --workspace --locked` (`46 passed`) and `scripts/run_cargo_deny.py` `--mode online`/`--mode offline` across all 4 graphs (after updating yanked `serde` `1.0.229 -> 1.0.230`).
  - Status: passed

- [x] 1.2 Add 3-version-group `scripts/check_release_versions.py` + `tests/packaging/test_release_versions.py` and wire into `.github/workflows/release.yml` at the 9-Python-artifact baseline.
  - Proof: `pytest tests/packaging/test_release_versions.py --fail-on-skip` passed (`6 passed`); `make check-fast REQUIRE_CODEX=1`, `mypy`, `basedpyright`, and `radon` passed with 0 issues.
  - Status: passed

- [x] 1.3 Port the 6 upstream Python `ast-grep` rules rebased to `packages/artagon-agent-gen/src/**`, refine `py_rule_config_profile_must_be_frozen`, and add rule tests/snapshots.
  - Proof: `make ast` (`19 passed; 0 failed` and 0 scan errors); `make rules-check REQUIRE_CODEX=1` (`0 issues`).
  - Status: passed

## Phase 2: Atomic Polyglot Import & Launchers (Checkpoints B -> C)

- [x] 1.4 Freeze `02361f63` tree/blobs/exclusions in `docs/IMPORT_MANIFEST.json` & fixture `SOURCES.json`; import `packages/artagon-agent-gen/**` (zero symlinks, pure `test_spdx_license_policy.py`, 6 zero-holdout fixtures, 11 `ast-grep` fixes, 8 security hardenings `A01`–`A06`/`SOL-9`/`A10`/`A13`–`A15`, prebuilt-only `rust_e2e`) and `rust/agent-gen-hooks-rs/**`; create root `conftest.py` and `tests/integration/test_hook_policy_schema_parity.py`; wire `pyproject.toml`, `uv.lock`, `flake.nix` (`python.withPackages`, `agentGenHooksRsPkg`), ADR-0006 allowlists, 10-Python release inventory, `check_diff.py`, and `ci.yml`.
  - Proof: `uv lock --check`; `cargo fmt --all --check`, `cargo clippy --workspace --all-targets --locked -- -D warnings`, 4-graph offline `scripts/run_cargo_deny.py`, `cargo test --workspace --locked` (`47 passed`), locked `-p hook-ipc --features client-http` (`15 passed`), locked `-p hook-server --features otlp` (`14 passed`); `AGENT_GEN_HOOKS_NO_BUILD=1 pytest -m rust_e2e --fail-on-skip` (`5 passed`); `pytest -m "not typing and not rust_e2e" --cov --fail-on-skip` (`3577 passed`, `90.66%` cov); `pytest -m typing --fail-on-skip` (`10 passed`); `bandit -r packages/artagon-agent-gen/src -ll` (`0 Medium/High`); extracted sdist (`1156 passed`, `test_spdx_license_policy.py` node IDs verified) + 4-mode deliberate-skip proofs (`rc=1`); 6 ported `ast-grep` known-bad rule probes (`rc=3`); `make check REQUIRE_CODEX=1` (`0 issues`); `nix build .#packages.aarch64-darwin.agent-gen` (`agent-gen 2.1.0` + `--allow-python-dsl` compile smoke), `nix build .#packages.aarch64-darwin.agent-gen-hooks` (`--version`), `nix build .#checks.aarch64-darwin.offline --no-link` (`exit 0`).
  - Status: passed

- [x] 1.5 Add Python 3.9-parseable workspace & sdist launchers (`scripts/agent-gen.py`, `packages/artagon-agent-gen/scripts/agent-gen.py`), update `tests/integration/test_external_repo_targeting.py`, ADR-0006 allowlists, and `docs/IMPORT_MANIFEST.json`.
  - Proof: `pytest tests/integration/test_external_repo_targeting.py packages/artagon-agent-gen/tests/test_v2_cli.py tests/packaging/test_nix_staging.py --fail-on-skip` (`127 passed`; direct, `python3 -I` shadow/metered-scrub, Python 3.9 AST + re-exec & exit `2` diagnostics); unpacked sdist `scripts/agent-gen.py` direct + `python3 -I` shadow/metered-scrub probes passed; `make check REQUIRE_CODEX=1` (`0 issues`); `nix build .#checks.aarch64-darwin.offline --no-link` (`exit 0`); standalone `git archive` probe passed without `../artagon-scripts`.
  - Status: passed

## Phase 3: CI, Polyglot Release, Parity & Promotion (Checkpoint D)

- [x] 1.6 Add `scripts/check_branch_coverage.py` (`>= 85%` pure branch ratio), update `.github/workflows/ci.yml` (`agent-gen-only`, `agent-gen-darwin-fs`, `agent-gen-hooks-rs`, Linux+macOS `nix-offline`, `bandit`, `typing`, py3.9), atomically add Rust release tarballs + unified `SHA256SUMS` + polyglot consumer matrix to `.github/workflows/release.yml` & `check_release_versions.py`, and update `Makefile`, `make/targets.yaml`, `.pre-commit-config.yaml`, `tests/test_makefile.py`.
  - Proof: `pytest tests/test_check_branch_coverage.py tests/test_makefile.py tests/packaging/test_release_versions.py --fail-on-skip` (`24 passed`); `make gate REQUIRE_CODEX=1` passed end-to-end (`agent-gen` fresh-JSON pure branch ratio `85.91% >= 85%`, online 4-graph `run_cargo_deny.py`, Rust feature tests, prebuilt `rust_e2e`, `typing`, `bandit`, `hotpath`, `3594 passed` at `90.63%` coverage).
  - Status: passed

- [x] 1.7 Add `tests/integration/test_harness_registry_parity.py`, `tests/integration/test_skill_verdict_parity.py`, `tests/test_root_marketplace_manifests.py`, and admit the two parity tests into `flake.nix` `workspaceTestEnv`.
  - Proof: `make check REQUIRE_CODEX=1` (`0 issues`); `pytest tests/integration tests/test_root_marketplace_manifests.py --fail-on-skip` (`55 passed`); `nix build .#checks.aarch64-darwin.offline --no-link` (`exit 0`, exercising both parity suites inside `workspaceTestEnv` while keeping `test_root_marketplace_manifests.py` checkout-only).
  - Status: passed

- [x] 1.8 Update root docs (`README.md`, `ABOUT.md`, `CONTRIBUTING.md`, `AGENTS.md`), promote `agent-gen-cli` and `hook-policy-rust-runtime` specs into `openspec/specs/`, import and semantically reconcile `openspec/changes/rust-agent-gen-v3/**` (`0/32` unchecked), seal final `docs/IMPORT_MANIFEST.json`, and complete change evidence/review/verification artifacts.
  - Proof: `make openspec-check` (`openspec validate --all --strict --json`: `2.4.0`, `8 passed, 0 failed, 0 warnings`, zero `"Archive would refuse"`); `docs/IMPORT_MANIFEST.json` sealed (`phase: "checkpoint-d-sealed"`, `609` verified outputs, zero symlinks/holdouts/`target/`, all deliberate deletions absent); `make check REQUIRE_CODEX=1` (`0 issues`); `nix build .#checks.aarch64-darwin.offline --no-link` (`exit 0`); `make gate REQUIRE_CODEX=1` (`exit 0`, `3611 passed`, `90.64%` coverage, `agent-gen` fresh-JSON pure branch ratio `>= 85%`, online 4-graph `cargo-deny`, prebuilt `rust_e2e`, `typing`, `bandit`, `hotpath`).
  - Status: passed
