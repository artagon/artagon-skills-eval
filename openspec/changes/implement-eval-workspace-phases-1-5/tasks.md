# Tasks: Implement Standalone `artagon-skills-eval` Workspace (Phases 1–5)

All tasks operate inside `artagon-skills-eval` with zero edits to consumer repositories. Check off a task only after implementation and verification pass in the same worktree.

## Phase 1: Complete Core Domain, Runtime, Plugins & Nix Staging

- [x] 1.1 Implement pure `artagon_eval_core.domain` modules (`billing`, `splits`, `protocol`, `auth`, `capability`, `model_spec`, `schedule`, `stats`, `outcome`, `judge_policy`, `trace_models`, `assertions`, `planner`) using strict `FrozenModel`, `Expression`, and `rpds-py` with zero `Any` or I/O imports.
  - Proof: `HYPOTHESIS_PROFILE=ci uv run --frozen pytest packages/artagon-eval-core/tests tests/typing/ --fail-on-skip -q && uv run --frozen mypy && uv run --frozen basedpyright && uv run --frozen lint-imports`
  - Status: passed (405 passed, 0 failed, 0 skipped; mypy 0 errors in 89 files; basedpyright 0 errors/0 warnings in 89 files; lint-imports 6/6 kept; all src modules <= 300 LOC)
- [x] 1.2 Split typed Effect `Protocol` interfaces under `artagon_eval_core.ports` (`subprocess`, `filesystem`, `custody`, `keyring`, `telemetry`, `scrubber`) and provide deterministic in-memory test fakes.
  - Proof: `uv run --frozen mypy && uv run --frozen basedpyright && uv run --frozen lint-imports && uv run --frozen pytest packages/artagon-eval-core/tests -q`
  - Status: passed (mypy 0 errors in 89 files; basedpyright 0 errors/0 warnings in 89 files; lint-imports 6/6 kept; core suite 396 passed + 9 typing passed = 405 passed)
- [x] 1.3 Implement shared `artagon_eval_core.runtime` primitives (`jcs`, `latch`, `child_env`, `proposer`, `pins`, `patch`, `curation`) eliminating duplicate latches, env builders, and patch verifiers across adapters.
  - Proof: `HYPOTHESIS_PROFILE=ci uv run --frozen pytest packages/artagon-eval-core/tests -m property --fail-on-skip -q && uv run --frozen radon cc -n C packages/artagon-eval-core/src`
  - Status: passed (101 workspace property tests passed, 0 failed, 0 skipped under `HYPOTHESIS_PROFILE=ci`; radon cc -n C reports 0 Grade-C+ functions)
- [x] 1.4 Complete `artagon_eval_core.plugins` (`hookspecs`, lazy `importlib.metadata` `PluginRegistry`, and 4-dialect `hooks_compiler`) with fail-closed `AdapterUnavailableError` (`exit 69`).
  - Proof: `uv run --frozen pytest packages/artagon-eval-core/tests --fail-on-skip -q && uv run --frozen lint-imports`
  - Status: passed (full workspace 822 passed, 0 skipped, 92.69% branch coverage; core+typing 405 passed; lint-imports 6/6 kept)
- [x] 1.5 Complete ADR-0006 `artagon_eval_core.packaging` (`staging` with `O_NOFOLLOW` `0700` stager, `selfcheck`, zero-dep AST `boundary_check`) and add `tests/packaging/{test_version_bounds,test_license_guard,test_nix_staging}.py` wired into `flake.nix` `checks.<system>.offline`.
  - Proof: `uv run --frozen pytest tests/packaging/ --fail-on-skip -q && uv run --frozen harness-eval-nix-check --offline`
  - Status: passed (59 passed, 0 failed, 0 skipped; `harness-eval-nix-check --offline` exit 0 with schema_count=10, harness_count=5, boundary_violations=0; `nix-instantiate --parse flake.nix` OK)

## Phase 2: Core Shell, 4-CLI Decoders, DuckDB Store, Shims & `harness-eval` CLI

- [x] 2.1 Implement `artagon_eval_core.shell.transcript` (`claude`, `codex`, `agy`, `copilot`, `otel_reducer`, `fusion`) with derived `hook_lifecycle`/`subagent` spans, normalized `hook_events`, pre-serialization secret/PII redaction, and `shell/multiplexers` (`ntm`, `herdr`, `cao`, `hcom`) keeping every module `<= 300` LOC and `CC <= 8`.
  - Proof: `uv run --frozen pytest packages/artagon-eval-core/tests --fail-on-skip -q && uv run --frozen radon cc -n C packages/artagon-eval-core/src`
  - Status: passed (core+integration 677 passed, 0 failed, 0 skipped; transcript+multiplexer 62 passed with exact golden_v0 parity; radon cc -n C reports 0 Grade-C+ functions; 155/155 src modules <= 300 LOC)
- [x] 2.2 Implement `artagon_eval_core.shell` execution & custody modules (`catalog_loader`, `model_resolver`, `workspace`, `custody_fs` with `flock` `<= 3` holdout cap, `materializer` with macOS fail-closed subscription auth including `COPILOT_EVAL_GITHUB_TOKEN`, read-only `keyring`, RFC 8785 `cassette`, loopback `otlp_sink`, `judge_runner`, `trial_executor`).
  - Proof: `HYPOTHESIS_PROFILE=ci uv run --frozen pytest packages/artagon-eval-core/tests --fail-on-skip -q`
  - Status: passed (full CI workspace 1106 passed, 0 failed, 0 skipped, 88.29% branch coverage; custody/execution/judge 138 passed + default `fuse_headless_trial` fusion verified)
- [x] 2.3 Implement `artagon_eval_core.store` (`parquet_writer`, `duckdb_query`, `sql_guard`, `otlp_export`) with pre-redacted 6-table Parquet compaction (`trials`, `spans`, `tool_calls`, `mcp_calls`, `file_diffs`, `hook_events`), root-span OTLP `Span.Event` hook telemetry export (JSON & Protobuf), holdout split/HMAC guards, and loopback endpoint checks.
  - Proof: `uv run --frozen pytest packages/artagon-eval-core/tests --fail-on-skip -q`
  - Status: passed (677 passed, 0 failed, 0 skipped; `artagon_eval_core.store` enforced below `cli`/`shell` and above `runtime` in `import-linter` 6/6 kept and `boundary_check.py` 0 violations)
- [x] 2.4 Complete ADR-0012 hot-path `artagon_eval_core.shims` (`trampoline`, `hook_sink` alongside `wire`, `scrub`) verified under `python -P -s -m` with `<= 5ms` latency and zero heavy imports.
  - Proof: `uv run --frozen pytest -m hotpath --fail-on-skip -q && uv run --frozen lint-imports`
  - Status: passed (15 passed, 0 failed, 0 skipped; zero banned imports under `-P -s -m`; 21-run stdlib-warmed `-P -s` cold shim delta 3.56 ms <= 5.0 ms [shim median 3.90 ms vs baseline 0.35 ms], socket p95 11.27 ms <= 250.0 ms; lint-imports 6/6 kept)
- [x] 2.5 Implement full Typer `harness-eval` subcommands (`cmd_auth`, `cmd_campaign`, `cmd_trace`, `cmd_ops`, `nix-shell`, `schema export`), Py3.9-parseable stdlib `scripts/{harness-eval,harness-eval-nix-check}.py` with billing-var parity tests, and external `--repo-root`/`--config-dir` 4-layer overlay tests in `tests/integration/test_external_repo_targeting.py`.
  - Proof: `uv run --frozen pytest tests/integration/ packages/artagon-eval-core/tests --fail-on-skip -q && uv run --frozen harness-eval --help`
  - Status: passed (677 passed, 0 failed, 0 skipped; `harness-eval --help`, `./scripts/harness-eval.py version`, `./scripts/harness-eval-nix-check.py --offline`, `harness-eval-nix-check --offline` exit 0; mypy 0 errors in 156 files; basedpyright 0 errors/0 warnings; ruff check & format clean; ast-grep 5/5 tests & 0 scan findings; openspec validate --all --strict 1/1 passed)

## Phase 3: `artagon-eval-skills`, `skills-ref` Linter & Unified `skill-eval` CLI

- [x] 3.1 Implement `artagon_eval_skills.contracts` (`suite`, `results`, `inventory`, `overlays`) using strict `FrozenModel` with zero import-time disk I/O and fail-closed overlay validation.
  - Proof: `HYPOTHESIS_PROFILE=ci uv run --frozen pytest packages/artagon-eval-skills/tests --fail-on-skip -q`
  - Status: passed (full CI workspace 1306 passed, 0 failed, 0 skipped, 88.76% branch coverage; `tests/integration/ packages/artagon-eval-skills/tests` 523 passed, 0 failed, 0 skipped; direct `jsonschema>=4.23.0` declared; zero import-time disk I/O verified)
- [x] 3.2 Implement `artagon_eval_skills.lint` (`portability`, `security` with hidden Unicode + `SecretVault`, `plugin_parity`, `runner`) on top of isolated `spec_adapter.py` and verify `skills-ref` isolation via `lint-imports`.
  - Proof: `uv run --frozen pytest packages/artagon-eval-skills/tests --fail-on-skip -q && uv run --frozen lint-imports`
  - Status: passed (523 passed in integration+skills suite; `lint-imports` 6/6 kept with `skills_ref` strictly isolated to `spec_adapter.py`; `SecretVault` two-stage cached `detect-secrets` prefilter reduced 34-skill security scan to 1.59s; `shims/scrub.py` tightened against `Basic <prose>` and `\n@app.task` false positives; `skill-lint --skills-dir skills` exit 0 with 3/3 skills passed)
- [x] 3.3 Implement PyYAML `artagon_eval_skills.generator.emitters` (`eval.yaml`, `tasks/*.yaml`, `trigger_tests.yaml`, `tasks.skillopt.json` with `--check`) and migrate the single canonical 47-file fixture tree to `packages/artagon-eval-skills/tests/fixtures/skill_eval_execution/`.
  - Proof: `uv run --frozen pytest packages/artagon-eval-skills/tests --fail-on-skip -q`
  - Status: passed (523 passed in integration+skills suite; 47/47 fixtures byte-verified with inventory SHA-256 `bf77385a3d622f1a1ddbd865a067422e52d5a931429da9f6f40c7754b537ceb3`; Waza `model: default` and SkillOpt train/val holdout quarantine verified)
- [x] 3.4 Implement `artagon_eval_skills.workflows` (`lanes_build`, `lanes_run`, `lanes_score`, `gate`, `promote`, `report`, `purge`, `ntm_lab`, `native_compat`) and unified `skill-eval` / `skill-lint` Typer CLIs enforcing holdout quarantine and `GateAccepted -> 100644 promotion.patch`.
  - Proof: `HYPOTHESIS_PROFILE=ci uv run --frozen pytest packages/artagon-eval-skills/tests --fail-on-skip -q && uv run --frozen radon cc -n C packages/artagon-eval-skills/src`
  - Status: passed (full CI workspace 1306 passed, 88.76% branch coverage; `radon cc -n C packages/*/src` 0 Grade-C+ functions; 196/196 `packages/*/src/**/*.py` <= 300 LOC; `runtime/patch.py` supports both `skills/<skill>/...` and `plugins/<plugin>/skills/<skill>/...` unified-diff targets while confining staged `0600` patches strictly under `0700` `scratch/`; `skill-eval --help`, `skill-lint --help`, `mypy` 0 errors/197 files, `basedpyright` 0 errors, `ruff check` & `format` clean, `harness-eval-nix-check --offline` exit 0)
- [x] 3.5 Execute read-only cross-repo parity check (`skill-eval generate --check`, `skill-eval validate-results --all`, `skill-lint --all-plugins`) against an external multi-plugin Agent Skill repository via `--repo-root` and confirm zero hardcoded `artagon-scripts` paths under `packages/*/src/`.
  - Proof: `uv run --frozen pytest tests/integration/ --fail-on-skip -q && ast-grep scan --config sgconfig.yml`
  - Status: passed (`tests/integration/` 13 passed, 0 failed, 0 skipped; `ast-grep test` 5/5 passed & `ast-grep scan` 0 findings; real read-only parity run against sibling multi-plugin repo verified `validate-results --all` exit 0 [16 artifacts: 3 legacy manifests, 13 audited legacy summaries], `generate --check` read-only drift detection exit 2 [1174 legacy artifacts], `skill-lint --all-plugins` fail-closed exit 2 on legacy kimi manifest refs, `skill-lint --plugin-dir` exit 0 on `artagon-ste` [13/13] & `artagon-ripwire` [17/17], sibling `git status --short` unchanged, 0 sibling-repo literals under `packages/*/src/`; `openspec validate --all --strict` 1/1 passed)

## Phase 4: Benchmark/Validation Adapters (`waza`, `skillspec`) & Plugin/APM Packaging

- [x] 4.1 Implement `packages/artagon-eval-waza` (`compiler/`, `exporter/`, `runner/`, `waza_pin.json`, `plugin.py`) consuming core `runtime/` primitives with isolated `--fail-on-skip` tests.
  - Proof: `uv run --frozen pytest tests/conftest.py packages/artagon-eval-waza/tests --fail-on-skip -q && uv run --frozen lint-imports`
  - Status: passed (121 passed, 0 failed, 0 skipped; full CI workspace 1,772 passed, 0 failed, 0 skipped, 89.53% branch coverage; lint-imports 6/6 kept; radon cc -n C 0 Grade-C+; max 278 LOC; `"validation": "val"` added to core `SPLIT_ALIASES` and `"waza-outcome"` added to `OfflineScoringRequest.sink_name`; live CLI/service `waza-outcome` trace export verified in `test_cli_wiring_integration.py`)
- [x] 4.2 Implement `packages/artagon-eval-skillspec` (`pin_runner.py`, `phase1_search.py`, `skillspec_pin.json`, `plugin.py`) with isolated `--fail-on-skip` tests.
  - Proof: `uv run --frozen pytest tests/conftest.py packages/artagon-eval-skillspec/tests --fail-on-skip -q && uv run --frozen lint-imports`
  - Status: passed (289 passed, 0 failed, 0 skipped; lint-imports 6/6 kept; radon cc -n C 0 Grade-C+; max 264 LOC; token-exact subcommand allowlist/denylist, `test_executions == 0`, fail-closed sandbox exit 5, zero import-time reads verified)
- [x] 4.3 Finalize standalone multi-CLI native plugin and APM manifests (`plugin.json`, `.claude-plugin/{plugin,marketplace}.json`, `.agents/plugins/marketplace.json`, `.codex-plugin/plugin.json`, `.copilot-plugin/plugin.json`, `apm.yml`, `apm.lock.yaml`, `EXTENSION.md`) and update `skills/harness-eval*` references for standalone CLI entrypoints.
  - Proof: `uv run --frozen skill-lint --skills-dir skills && uv run --frozen skill-lint --plugin-dir . && uv run --frozen skill-eval generate --check --repo-root .`
  - Status: passed (`skill-lint --skills-dir skills` and `skill-lint --plugin-dir .` exit 0 with 3/3 skills passed, 0 errors, 0 warnings; `skill-eval generate --check --repo-root .` exit 0 with 3 skills processed, 26 files unchanged, 0 drifted; all 9 standalone manifests and 36 skill files verified with zero legacy/kimi/model-pin references)

## Phase 5: Optimizer/Observability Adapters & `v0.2.0` Release

- [ ] 5.1 Implement `packages/artagon-eval-dspy` (`lm_engine`, `gepa_runner`, `dspy_module`, `quarantine` with zero mutable dicts, `plugin.py`) and isolated `--fail-on-skip` tests.
  - Proof: `uv run --frozen pytest packages/artagon-eval-dspy/tests --fail-on-skip -q && uv run --frozen lint-imports`
  - Status: not run
- [ ] 5.2 Implement `packages/artagon-eval-skillopt` (`gateway`, `patch_merge`, `harvest`, `isolated_main` preserving `python3 -I`, `cli`, `skillopt_pin.json`, `plugin.py`) and verify Nix `.#skillopt` build and `skillopt-runner` proxy parity.
  - Proof: `uv run --frozen pytest packages/artagon-eval-skillopt/tests --fail-on-skip -q && nix build .#skillopt --no-link`
  - Status: not run
- [ ] 5.3 Implement `packages/artagon-eval-evoskill` (`loader` with zero import-time `sys.meta_path` mutation, `solver`, kernel-sandboxed `evolver`, `plugin.py`) and isolated `--fail-on-skip` tests.
  - Proof: `uv run --frozen pytest packages/artagon-eval-evoskill/tests --fail-on-skip -q && uv run --frozen lint-imports`
  - Status: not run
- [x] 5.4 Implement `packages/artagon-eval-observability` (`phoenix_sink` Apache-2.0 only, `mlflow_sink` `mlflow-tracing` + optional `mlflow-skinny`, `offline_scorer`, `plugin.py`) and verify zero `Elastic-2.0` pulls via `test_license_guard.py`.
  - Proof: `uv run --frozen pytest tests/conftest.py packages/artagon-eval-observability/tests tests/packaging/test_license_guard.py --fail-on-skip -q`
  - Status: passed (66 passed, 0 failed, 0 skipped; Wave-4 adapter+packaging suite 529 passed, 0 skipped; isolated SPDX license guard passed 16/16 in `--extra phoenix` [102 pkgs], `--extra mlflow` [93 pkgs], and `--extra mlflow-skinny` [107 pkgs] with 0 `Elastic-2.0` or `arize-phoenix` packages in `uv.lock` or installed cells; core `cli/wiring_trace.py` forwards validated custody/key pair, confined scratch `out_path`, and `--mlflow-experiment-id` selector; mypy 0 errors/232 files, basedpyright 0 errors, ruff check & format clean, ast-grep 5/5 tests & 0 scan findings, 231/231 src modules <= 300 LOC, `harness-eval-nix-check --offline` exit 0, `nix-instantiate --parse flake.nix` & `nix eval .#checks` OK, `openspec validate --all --strict` 1/1 passed)
- [ ] 5.5 Add `.github/workflows/release.yml` (SHA-pinned actions, `harden-runner`), expand `.github/workflows/ci.yml` with the 7-leg adapter matrix + `nix-offline` + `plugin-and-apm` jobs, cut `v0.2.0` wheels/sdist/`SHA256SUMS`/`schemas-v0.2.0.tar.gz`, and complete `review.md` and `verification.md` evidence before archiving.
  - Proof: `openspec validate --all --strict && uv run --frozen pytest --cov --fail-on-skip -q && ast-grep test --config sgconfig.yml && ast-grep scan --config sgconfig.yml`
  - Status: not run
