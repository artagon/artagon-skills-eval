# Changelog

All notable changes to `artagon-skills-eval` are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

- Reserved for post-`0.2.0` changes and consumer cutover follow-ups tracked in [openspec/project.md](openspec/project.md).

## [0.2.0] - 2026-12-02

Full Phases 1–5 standalone evaluation workspace, decoupled adapter ecosystem, plugin/APM packaging, and GitHub community health infrastructure (specified in [openspec/changes/implement-eval-workspace-phases-1-5/proposal.md](openspec/changes/implement-eval-workspace-phases-1-5/proposal.md)).

### Added

- **Core Foundation and Runtime (`artagon-eval-core`):**
  - Complete pure FCIS domain models (`billing`, `splits`, `protocol`, `auth`, `capability`, `model_spec`, `schedule`, `stats`, `outcome`, `judge_policy`, `trace_models`, `assertions`, `planner`), typed effect `ports/`, shared `runtime/` primitives, lazy Pluggy `plugins/`, and ADR-0006 `O_NOFOLLOW` host stager and AST boundary check.
  - 4-CLI transcript decoders (`claude`, `codex`, `agy`, `copilot`), Tier-1/Tier-2 execution multiplexers (`headless`, `ntm`, `herdr`, `cao`), 4-layer trace fusion, read-only 6-table Parquet/DuckDB analytical store (`trials`, `spans`, `tool_calls`, `mcp_calls`, `file_diffs`, `hook_events`), RFC 8785 MCP cassette replay, vendor-blind judging, ADR-0012 `-P -s -m` hot-path shims (`trampoline`, `hook_sink`), full Typer `harness-eval` CLI, and 4-layer external repository config overlays (`--repo-root`, `--config-dir`).
- **Skill Evaluation Platform (`artagon-eval-skills`):**
  - Frozen `eval-v2` suite, result, inventory, and overlay contracts with zero import-time disk I/O.
  - Tier-1 portability/security and Tier-2 manifest/contract linters layered over official `agentskills.io` `skills-ref` Tier-0 parsing.
  - Deterministic PyYAML suite generator (`--check`), subscription-only paired holdout gate (`R >= 3`, `flock`-guarded `<= 3` ledger cap), `GateAccepted`-gated `100644` `promotion.patch` workflow, and unified `skill-eval` and `skill-lint` CLIs.
- **Six Independent Lazy Pluggy Adapters:**
  - `artagon-eval-waza` (`[waza]`): Waza `v0.41.0` compiler (`--trust-suite-code` gated), runners, and `EvaluationOutcome` exporter.
  - `artagon-eval-skillspec` (`[skillspec]`): SkillSpec validation, boundary, routing benchmark, and Phase-1 search adapter.
  - `artagon-eval-dspy` (`[dspy]`): Subscription-only DSPy `3.5.0`, GEPA `0.1.4`, and `pyDSP` optimizer adapters over `QuarantinedOptimizerCorpus`.
  - `artagon-eval-skillopt` (`[skillopt]`): Isolated `python3 -I` SkillOpt `0.2.0` Sleep Backend adapter and `.#skillopt` Nix closure.
  - `artagon-eval-evoskill` (`[evoskill]`): Scoped EvoSkill `2.0.0` loader (zero import-time `sys.meta_path` mutation), multi-CLI solver, and kernel-sandboxed Evolver.
  - `artagon-eval-observability` (`[phoenix]`, `[mlflow]`): Strictly Apache-2.0 Arize Phoenix OTel/Client protobuf sink, MLflow 3 OTLP sink, and zero-LLM offline verdict scorers.
- **Standalone Plugin, APM, and Release Packaging:**
  - Native multi-CLI plugin and marketplace manifests (`plugin.json`, `.claude-plugin/`, `.codex-plugin/`, `.copilot-plugin/`, `.agents/plugins/marketplace.json`), `apm.yml` / `apm.lock.yaml`, `EXTENSION.md`, standalone `skills/harness-eval*` bundles, and `v0.2.0` release workflow artifacts.
- **GitHub Ecosystem and Community Health Files:**
  - Added [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md), [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md), [SUPPORT.md](SUPPORT.md), [CHANGELOG.md](CHANGELOG.md), `.github/CODEOWNERS`, `.github/dependabot.yml` (`github-actions`, `uv`, `npm`), `.github/PULL_REQUEST_TEMPLATE.md`, and contact links in `.github/ISSUE_TEMPLATE/config.yml`.

### Changed

- Standardized active harness catalogs on 4 evaluated CLIs (`claude`, `codex`, `agy`, `copilot`) plus catalog-only `grok`, removing `kimi` from schemas and provider catalogs.
- Expanded 4-layer trace storage to 6 tables including pre-scrubbed `hook_events`.
- Mirrored project-local engineering skills (`artagon-python v3.0.0` and `artagon-dspy` `3.5.0` / `gepa 0.1.4`) under `.agents/skills/`, excluded from the ADR-0006 Nix clean-source allowlist.

## [0.1.0-bootstrap] - 2026-11-24

Phase-0 greenfield repository bootstrap extracted cleanly from `artagon/artagon-scripts@4bc7df28c98704b344c91fce2c710d182a72144b` via `git archive` with explicit `Origin-Repo` provenance (see [docs/PROVENANCE.md](docs/PROVENANCE.md)).

### Added

- Root umbrella package (`artagon-skills-eval`) and 8 `uv` workspace members (`artagon-eval-core`, `artagon-eval-skills`, and 6 lazy Pluggy adapter stubs).
- Strict `FrozenModel`, `Expression 6.0.1`, `rpds-py`, capability-sealed `RedactedStr`, `SecretVault`, and 11-variant `EvalError` / `NormativeExitCode` primitives.
- Official `agentskills.io` `skills-ref` (`0.1.1`) Tier-0 linter isolated inside `artagon_eval_skills.spec_adapter`.
- Single canonical `data/` asset tree (Draft 2020-12 JSON schemas, harness YAMLs, `providers.json`, `keychain-services.json`), 9 Architecture Decision Records ([docs/adr/](docs/adr/)), and OpenSpec `2.1.0` `spec-driven-evidence` governance.
- Mechanical quality gates: `ruff`, `mypy --strict`, `basedpyright --strict`, `radon cc -n C`, 6 `import-linter` contracts, 5 Python `ast-grep` rules, Hypothesis property-test profiles (`dev`/`ci`/`thorough`), and locked `nixos-26.05` [flake.nix](flake.nix) with ADR-0006 clean-source guards.

[Unreleased]: https://github.com/artagon/artagon-skills-eval/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/artagon/artagon-skills-eval/releases/tag/v0.2.0
[0.1.0-bootstrap]: https://github.com/artagon/artagon-skills-eval/commit/8f25a47
