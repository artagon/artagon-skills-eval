# eval-adapters-and-release Specification

## Purpose
Six mutually independent lazy Pluggy adapters (`waza`, `skillspec`, `dspy`, `skillopt`, `evoskill`, `observability`), standalone multi-CLI plugin/APM manifests, and `v0.2.0` release packaging.

## Requirements

### Requirement: Mutually Independent Benchmark and Validation Adapters (`waza`, `skillspec`)
`artagon-eval-waza` (`compiler/`, `exporter/`, `runner/`, `waza_pin.json`) and `artagon-eval-skillspec` (`pin_runner`, `phase1_search`, `skillspec_pin.json`) SHALL register via `artagon_eval.benchmarks`, `artagon_eval.sinks`, and `artagon_eval.optimizers` entry points, consume core `runtime/` primitives (zero duplicate latches/env builders), and import zero sibling adapter packages.

#### Scenario: Running isolated benchmark adapter matrix leg with zero skips
- GIVEN a virtual environment containing `artagon-eval-core`, `artagon-eval-skills`, and `artagon-eval-waza` only
- WHEN `pytest --fail-on-skip` and `lint-imports` execute
- THEN all Waza compiler/exporter/runner tests SHALL pass with `0` skipped tests and `0` cross-adapter imports.

### Requirement: Isolated Optimizer Adapters (`dspy`, `skillopt`, `evoskill`)
`artagon-eval-dspy`, `artagon-eval-skillopt`, and `artagon-eval-evoskill` SHALL run as independent Pluggy packages registering via `artagon_eval.optimizers`. `QuarantinedOptimizerCorpus` SHALL reject `TestEvalCase` and mutable dicts; `skillopt` SHALL preserve `python3 -I` isolation and Nix `.#skillopt`; `evoskill` SHALL scope dist loading without import-time `sys.meta_path` mutation.

#### Scenario: Importing artagon-eval-evoskill leaves sys.meta_path unchanged
- GIVEN a Python process before and after `import artagon_eval_evoskill`
- WHEN `sys.meta_path` is compared
- THEN `sys.meta_path` SHALL remain identical until scoped loader execution explicitly runs and cleans up.

#### Scenario: Proxying skillopt-runner when adapter is absent
- GIVEN an installation without the `[skillopt]` extra
- WHEN `skillopt-runner --help` or an execution command runs
- THEN `artagon_eval_core.cli.skillopt_proxy` SHALL fail closed with exit code `69` (`AdapterUnavailableError`) rather than raising `ModuleNotFoundError`.

### Requirement: Apache-2.0 Observability Adapter (`observability`)
`artagon-eval-observability` (`phoenix_sink`, `mlflow_sink`, `offline_scorer`, `plugin.py`) SHALL depend strictly on Apache-2.0 Phoenix packages (`arize-phoenix-otel`, `arize-phoenix-client`, `openinference-semantic-conventions`) and `mlflow-tracing` (with optional `mlflow-skinny`), never pulling `Elastic-2.0` `arize-phoenix`.

#### Scenario: Verifying zero Elastic-2.0 packages in observability matrix leg
- GIVEN an isolated environment with `artagon-eval-observability` installed
- WHEN `tests/packaging/test_license_guard.py` executes
- THEN zero distributions SHALL carry `Elastic-2.0` and zero `arize-phoenix` core server distributions SHALL be present.

### Requirement: Standalone Multi-CLI Plugin, APM Manifests, and `v0.2.0` Release Artifacts
Standalone plugin and APM manifests SHALL stay pointed at `skills/`. `.github/workflows/release.yml` and `scripts/check_release_versions.py` SHALL validate all 3 version groups (`eval` 9 Python packages, `agent-gen` Python package, `agent-gen-hooks-rs` Linux/macOS tarballs), unified `SHA256SUMS`, archive hygiene, and a polyglot consumer matrix before publish.

#### Scenario: Validating standalone skills and plugin manifests in CI
- GIVEN the repository checkout with updated standalone `skills/harness-eval*` and plugin manifests
- WHEN `skill-lint --plugin-dir .` runs
- THEN Tier-0 (`skills-ref`), Tier-1, and Tier-2 manifest parity checks SHALL pass with zero broken links or legacy `plugins/artagon-harness-eval/` references.

#### Scenario: Validating three-group polyglot release inventory and consumer matrix before publish
- GIVEN built dist artifacts for the 10 Python packages, `schemas-v*.tar.gz`, Linux/macOS `agent-gen-hooks-*.tar.gz` tarballs, and unified `SHA256SUMS`
- WHEN `scripts/check_release_versions.py` and the polyglot consumer matrix execute before `publish`
- THEN archive hygiene SHALL reject holdouts, symlinks, and `target/` segments, clean default/`[agent-gen]`/standalone installs SHALL preserve isolation, and both native lanes SHALL run UDS hook dispatch under a mutated `PATH`.
