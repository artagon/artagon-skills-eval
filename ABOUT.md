# About Artagon Skills Eval

## Overview

Artagon Skills Eval is a polyglot Python, Rust, and Nix monorepo for evaluating Agent Skills, running coding-harness campaigns, and compiling multi-harness agent, skill, hook, plugin, and MCP definitions (`artagon-agent-gen` + `rust/agent-gen-hooks-rs`). It owns campaign protocols, evaluation contracts, runtime code, portable operator skills, and decoupled compilation/hook runtimes while consumer repositories retain their own skills, suites, overlays, and run artifacts.

## Design Guarantees

- **Functional Core / Imperative Shell (FCIS).** Frozen domain models express decisions without I/O. Typed ports connect the imperative shell to processes, storage, and other effects.
- **Typestate.** A draft becomes a resolved protocol and then a frozen manifest. Optimizers receive train and validation cases, and only an accepted gate can authorize a promotion patch. Skill evaluations require subscription authentication. General campaigns can use explicitly authorized API credentials with a finite budget.
- **Secret redaction.** The scrubber mints the sealed `RedactedStr` type. Error envelopes and trace records carry scrubbed diagnostics across persistence and export boundaries.
- **Lazy adapters and parser isolation.** Pluggy entry points load integrations on demand. Missing adapters return exit 69. Only the skills spec adapter accesses the upstream `skills-ref` parser.
- **Clean Nix sources.** The Nix flake uses a source allowlist. An evaluation-time guard rejects forbidden paths, including credentials, local environments, holdouts, and scratch output. [ADR-0006](docs/adr/0006-staged-locked-nix-environment.md)
- **Small hot-path shims.** The `-P -s -m` entry points use the standard library and optional `msgspec`. Import contracts enforce this dependency boundary. [ADR-0012](docs/adr/0012-standalone-capability-driven-artagon-harness-eval.md)
- **Apache-2.0 Phoenix integration.** The Phoenix extra uses the client and OpenTelemetry packages. The dependency license policy excludes the Elastic-licensed Phoenix server and eval packages. [ADR-0016](docs/adr/0016-unified-subscription-skill-eval-and-adapter-architecture.md)
- **EvoSkill isolation.** Sandboxed candidates have no network access and receive no ambient OAuth credentials. The explicit `--allow-unsandboxed-candidates` fallback uses the tool-free `reflect_no_tools` profile and records the integrity downgrade. Brokered hosted inference is deferred beyond `v0.2.0`.

## Capability Domains

- **Core harness engine.** Capability discovery and preflight lead into a frozen protocol, isolated trials, verified evidence, and paired analysis.
- **Skill evaluation and lint.** Tier 0 validates `SKILL.md` with `skills-ref`. Tier 1 checks repository portability and security rules. Tier 2 checks plugin manifests and skill-evaluation contracts. The same package owns suite generation, lanes, the holdout gate, and promotion patches.
- **Local tracing and export.** Four layers cover command hooks, OpenTelemetry, native transcripts, and supervisor observations. Redaction precedes Parquet storage. Read-only DuckDB queries join `trials`, `spans`, `tool_calls`, `mcp_calls`, `file_diffs`, and `hook_events`. OTLP export carries hook events on root spans. [ADR-0011](docs/adr/0011-harness-eval-four-layer-trace-and-duckdb-store.md)
- **Independent Pluggy adapters.** Waza and SkillSpec provide benchmarking and validation. DSPy, SkillOpt, and EvoSkill support optimization. The observability adapter provides Phoenix and MLflow sinks and offline scoring.
- **Decoupled `artagon-agent-gen` compiler and Rust hook runtime.** [packages/artagon-agent-gen](packages/artagon-agent-gen/README.md) compiles multi-harness agents, skills, hooks, plugins, MCP configs, and AST lint checks (`agent-gen`) with zero cross-imports against `artagon-eval-*`. [rust/agent-gen-hooks-rs](rust/agent-gen-hooks-rs/Cargo.toml) (`hook-policy`, `hook-ipc`, `hook-server`) provides the isolated Edition 2024 Rust hook-policy runtime (`agent-gen-hooks`, `agent-gen-hook-dispatch`) with cross-language `hook-policy/v1` schema parity.
- **Hermetic Nix and portable plugins.** The flake exposes offline verification, dual Python closures (`eval`/`agent-gen` and `skillopt`), and `buildRustPackage` packaging for `agent-gen-hooks`. The native manifests and APM package share the operator skills under [skills/](skills/).

## Architecture & Directory Layout

```mermaid
flowchart TD
    CLI["CLI commands"] --> Shell["Imperative shell"]
    Shell --> Ports["Typed effect ports"]
    Ports --> Domain["Pure domain contracts"]
    Shell --> Adapters["Lazy Pluggy adapters"]
    Shell --> Store["Redacted Parquet and read-only DuckDB"]
```

```text
packages/
  artagon-agent-gen/           Decoupled multi-harness compiler, AST linter, and `agent-gen` CLI
  artagon-eval-core/           Domain, runtime, harness CLI, and trace store
  artagon-eval-skills/         Linter, skill contracts, and workflows
  artagon-eval-waza/           Waza benchmark and outcome export
  artagon-eval-skillspec/      SkillSpec benchmark and search
  artagon-eval-dspy/           DSPy, GEPA, and pyDSP optimizers
  artagon-eval-skillopt/       Isolated SkillOpt adapter
  artagon-eval-evoskill/       EvoSkill solver and Evolver adapter
  artagon-eval-observability/  Phoenix and MLflow sinks and offline scorers
rust/
  agent-gen-hooks-rs/          Isolated Rust Cargo workspace (`hook-policy`, `hook-ipc`, `hook-server`)
skills/                       Portable operator skills
tests/                        Workspace, packaging, and cross-package parity tests
openspec/                     Change artifacts and promoted capability specifications
nix/                          Version receipt for locked Nix Python closures and Rust tools
.github/workflows/            GitHub CI, polyglot release, and security workflows
```

## Pipeline & Verification

- **Core quality.** CI tests Python 3.12 and 3.13. It runs Ruff lint and format checks, mypy, basedpyright, exit-safe Radon, a 300-line source limit, native agent-rule and policy validation, Bandit security checks, negative typing contracts, and all 13 import-linter contracts. It runs property, hot-path, and coverage tests, checks Python 3.9 launchers, and verifies core-only dependency isolation.
- **Standalone `agent-gen` & Rust runtime legs.** `agent-gen-only` verifies hashed exports, zero-editable isolated install, unpacked sdist tests, and `>= 85%` pure branch coverage; `agent-gen-darwin-fs` runs macOS confinement checks; `agent-gen-hooks-rs` verifies MSRV `1.89`, stable `fmt`/`clippy`, online 4-graph `cargo-deny`, locked HTTPS/OTLP feature tests, and prebuilt-only `rust_e2e` across Linux and macOS.
- **Adapter matrix.** Isolated legs cover `waza`, `skillspec`, `dspy`, `skillopt`, `evoskill`, `phoenix`, `mlflow`, `mlflow-skinny`, and `all-adapters`. Each runs import checks, adapter tests, and the dependency license policy.
- **Repository and packaging checks.** CI checks ast-grep rules and strictly validates OpenSpec `2.4.0`. The `plugin-and-apm` job checks skill lint, generated suites, manifest parity, and the APM lock. The `nix-offline` matrix builds Linux (`x86_64-linux`) and macOS (`aarch64-darwin`) offline checks plus `default`, `skillopt`, `agent-gen`, and `agent-gen-hooks` packages. Local developers and agents share the same checks through the root [Makefile](Makefile) and commit hooks. [CI](.github/workflows/ci.yml) · [Pre-commit](.pre-commit-config.yaml)
- **Release.** Tagged builds produce 10 Python wheels and sdists, `schemas-v*.tar.gz`, deterministic Linux and macOS Rust hook-runtime tarballs, and unified `SHA256SUMS`. A polyglot consumer matrix verifies checksums, packaged schemas, and mutated-`PATH` emitted-hook binding before attestation and GitHub release creation. [Release workflow](.github/workflows/release.yml)
- **Security.** CodeQL scans Python and GitHub Actions. Dependency review gates pull requests on vulnerability severity and the license allowlist. [CodeQL](.github/workflows/codeql.yml) · [Dependency review](.github/workflows/dependency-review.yml)

## Quick Links

- [README](README.md) for installation, quickstarts, and CLI reference.
- [Contributing](CONTRIBUTING.md) and [AGENTS.md](AGENTS.md) for development guidance.
- [Architecture rules](docs/python-architecture-rules.md), [ADRs](docs/adr/), and [OpenSpec](openspec/project.md) for project decisions and contracts.
- [Changelog](CHANGELOG.md), [security policy](SECURITY.md), and [support](SUPPORT.md).

## Topics

`agent-skills` `skill-evaluation` `subscription-auth` `opentelemetry` `duckdb` `hypothesis` `pluggy` `nix` `apm` `openspec`

## Authors & License

Artagon maintains Artagon Skills Eval under the MIT license. [LICENSE](LICENSE) · [NOTICE](NOTICE)
