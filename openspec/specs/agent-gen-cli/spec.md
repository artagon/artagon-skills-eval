# agent-gen-cli Specification

## Purpose
Workspace-integrated `packages/artagon-agent-gen` Python `3.12+` / `3.13` multi-harness agent, skill, hook, plugin, MCP, and lint compiler (`agent-gen`) with isolated sdist/wheel packaging, strict FCIS architecture, confined `dir_fd` I/O, and hardened Rust hook runtime delegation.

## Requirements

### Requirement: Workspace-integrated Tier-2+3 Python package with isolated sdist/wheel contract
`packages/artagon-agent-gen` SHALL join the root `uv` workspace as the sole owner of `[project.scripts].agent-gen`, declaring only its 12 runtime dependencies, exposing optional umbrella extra `artagon-skills-eval[agent-gen]`, omitting member `uv.lock` and symlinks, and building an isolated sdist and wheel with Python `3.9`-parseable launchers.

#### Scenario: Independent sdist build and Python `3.9` launcher isolation
- GIVEN an unpacked `artagon-agent-gen` sdist outside the checkout and a Python `3.9` runtime
- WHEN `scripts/agent-gen.py` runs under `python3 -I` and the sdist builds a standalone wheel
- THEN the launcher SHALL scrub metered env vars, emit exit `2` diagnostics on Python `< 3.12` when re-exec is unavailable, and produce a wheel with zero `artagon-eval-*` dependencies.

### Requirement: Untouched sibling runtime, standalone package, and shell boundaries
`artagon_agent_gen` and `artagon_eval_*` SHALL remain decoupled sibling packages with zero cross-imports, leaving root `[project].dependencies`, `all-adapters`, `plugin.json`, `apm.yml`, and exported `skills/` untouched.

#### Scenario: Sibling standalone package and shell MCP sync contract remain unchanged
- GIVEN the unified monorepo with `packages/artagon-agent-gen` installed alongside eval packages
- WHEN `lint-imports`, `boundary_check`, and isolated clean-install probes run
- THEN zero cross-imports SHALL exist, default `artagon-skills-eval` installs SHALL exclude `artagon-agent-gen`, and standalone `artagon-agent-gen` installs SHALL exclude `artagon-eval-*`.

### Requirement: Strict FCIS layering and Tier-2+3 quality gates
`packages/artagon-agent-gen` SHALL enforce strict FCIS layering (`cli -> shell -> ports -> domain -> shims`), Ruff, `mypy --strict`, `basedpyright --strict`, Radon `CC <= 10`, `bandit`, `ast-grep` rules, 13 workspace `import-linter` contracts, and `>= 85%` pure branch coverage.

#### Scenario: Tier-2+3 static, determinism, architectural, and branch-coverage gates pass
- GIVEN the workspace checkout with `packages/artagon-agent-gen`
- WHEN `make gate REQUIRE_CODEX=1` and `scripts/check_branch_coverage.py` execute
- THEN all static, typing, AST, security, architecture, and pure branch-ratio checks SHALL pass with zero skipped tests.

### Requirement: Preserved top-level CLI verb grammar, lazy subcommand groups, and root trust flags
`agent-gen` SHALL preserve all top-level agent and MCP verbs, lazy `v2.1.0` subcommand groups (`mcp`, `skills`, `hooks`, `commands`, `rules`, `plugins`, `lint`), and explicit root trust flags without eager group loading.

#### Scenario: All preserved agent/MCP verbs, `v2.1.0` groups, and root trust flags resolve cleanly
- GIVEN the installed `agent-gen` console script
- WHEN `--help`, `--version`, and each verb or group `--help` execute
- THEN every preserved command, group, and trust flag SHALL resolve cleanly with exit `0`.

### Requirement: Lazy cold-start CLI isolation and dual-channel output
`agent-gen` cold start (`import artagon_agent_gen`, `--help`, `--version`) SHALL avoid importing heavy lazy dependencies (`expression`, `jsonschema`, `referencing`, `markdown_it`), reserve stdout for clean ANSI-free JSON under `--format json`, and route logs to stderr.

#### Scenario: Clean-process `sys.modules` isolation and ANSI-free JSON across color env flags
- GIVEN a fresh Python subprocess with `FORCE_COLOR=1` and `CLICOLOR_FORCE=1`
- WHEN `agent-gen --help`, `--version`, and JSON-mode commands run
- THEN forbidden lazy modules SHALL stay absent from `sys.modules` and stdout SHALL parse as clean ANSI-free JSON.

### Requirement: Unified `ExitCode(IntEnum)` with crash-from-drift separation
`agent-gen` SHALL project all expected domain, validation, trust, I/O, and drift outcomes onto typed `ExitCode(IntEnum)` values, reserving exit `10` for configuration drift and exit `70` for unexpected internal failures.

#### Scenario: Drift exits `10` while unexpected internal exceptions exit `70` cleanly
- GIVEN drift checks against modified outputs and an injected unexpected internal failure
- WHEN `agent-gen check` and the faulted command execute
- THEN drift SHALL exit `10` with metadata-only diagnostics and unexpected failures SHALL exit `70` without raw tracebacks in JSON mode.

### Requirement: Breaking `agent-gen/v2` wire schema and required discriminator tags
`agent-gen` SHALL enforce the `agent-gen/v2` wire schema with explicit discriminator tags across union variants, rejecting `agent-gen/v1` documents and untagged `RoleBody` payloads in both schema and Pydantic validation.

#### Scenario: Untagged `RoleBody` and `agent-gen/v1` specs fail closed in schema and Pydantic validation
- GIVEN an `agent-gen/v1` spec or an untagged `RoleBody` mapping
- WHEN schema and domain validators parse the input
- THEN validation SHALL fail closed with a typed schema error and zero generated writes.

### Requirement: Fail-closed executable trust and TOCTOU-free Python DSL loading
Executable `.py` specs SHALL require explicit `--allow-python-dsl` consent and execute inside an isolated `python -P -I -B` worker (`env={}`) with fail-closed `setrlimit`, worker-only AST compile, bounded stdout/stderr pipes, and process-group reaping.

#### Scenario: Untrusted DSL, poisoned `.pyc`, and self-attested trust keys fail closed
- GIVEN an untrusted `.py` spec, a poisoned `.pyc`, a self-attested trust key, or a runaway worker
- WHEN `agent-gen` loads the spec
- THEN untrusted inputs SHALL perform zero execution and runaway workers SHALL be reaped cleanly via `killpg`.

### Requirement: Confined `dir_fd` I/O, structural TOML ownership, and zero-leak redaction
All read and write roots SHALL acquire components via trusted `O_DIRECTORY | O_NOFOLLOW` dirfds, use no-clobber creation on absent hook paths, serialize writers on `(root_dev, root_ino)` locks, preserve structural TOML ownership, and emit metadata-only drift diagnostics.

#### Scenario: Confinement attacks, TOML marker smuggling, `jsonc` merge, and secret canaries fail closed safely
- GIVEN symlink/ancestor swaps, TOML marker smuggling, overlapping writers, or printable secret canaries in preexisting files
- WHEN confined I/O and drift checks execute
- THEN confinement attacks SHALL fail closed and drift output SHALL never echo preexisting printable content.

### Requirement: Pure `agentskills.io` naming, sidecar, compliance scanner, and APM models
Pure domain modules SHALL validate `agentskills.io` naming, sidecar metadata, hidden-Unicode smuggling, secret patterns, upload names, and APM contracts using frozen models without filesystem or network I/O.

#### Scenario: Multi-profile skill validation rejects hidden-Unicode smuggling, leaked secrets, and invalid upload names
- GIVEN skill inputs with hidden Unicode, secret patterns, or invalid upload names
- WHEN pure domain validators evaluate the inputs
- THEN every violation SHALL return structured domain errors with zero filesystem access.

### Requirement: Pure command, rule, 8-format plugin manifest, marketplace, and bundle models
Pure domain modules SHALL model commands, rules, all 8 plugin manifest formats, marketplaces, and portable bundles as strictly frozen Pydantic ADTs rejecting untagged unions, oversized Antigravity rules, and self-attested hook trust.

#### Scenario: Untagged unions, oversized Antigravity rules, and self-attested plugin hook trust fail closed
- GIVEN untagged unions, oversized Antigravity rule payloads, or self-attested plugin hook flags
- WHEN pure domain models validate the payloads
- THEN validation SHALL fail closed before any emitter runs.

### Requirement: Confined skill emitters and safe stdlib archive packer/unpacker
Skill emitters and stdlib archive packers/unpackers SHALL confine every path inside the target root, rejecting traversal, symlinks, hardlinks, and archive bombs before writing any file.

#### Scenario: Adversarial skill archives fail closed without writing outside the confined root
- GIVEN a skill archive containing traversal entries, symlinks, or size-limit overflows
- WHEN `agent-gen skills unpack` processes the archive
- THEN unpacking SHALL fail closed and leave zero files outside the confined root.

### Requirement: Operator-trust hook emitters and command, rule, and 8-manifest plugin emitters
Hook emitters SHALL require explicit operator trust, forbid hooks in portable bundles, acquire trust pin files via private non-worktree `O_DIRECTORY | O_NOFOLLOW` dirfds, and emit schema-valid hook, command, rule, and 8-manifest plugin outputs.

#### Scenario: Untrusted hooks exit `6`, portable-bundle hooks exit `3`, and trusted hooks emit schema-valid configs
- GIVEN untrusted hook specs, portable bundles containing hooks, and operator-trusted hook specs
- WHEN hook and plugin emitters execute
- THEN untrusted hooks SHALL exit `6`, portable-bundle hooks SHALL exit `3`, and trusted specs SHALL emit schema-valid files.

### Requirement: Extended MCP and agent harness emitters
MCP and agent emitters SHALL support all 11 agent targets and 12 MCP providers while enforcing harness-specific wire formats, transport schemas, and secret-reference safety constraints.

#### Scenario: Extended MCP providers and extended agent targets enforce harness-specific wire and safety constraints
- GIVEN multi-provider agent and MCP specifications
- WHEN compilation runs across all 11 agent targets and 12 MCP providers
- THEN emitted artifacts SHALL satisfy every target wire schema and reject disallowed inline secrets.

### Requirement: `31/31` verbatim schema provenance, emitted-artifact coverage, and `plugins/artagon-qmd` cutover
`packages/artagon-agent-gen` SHALL embed all `31/31` verbatim provider schemas under `src/artagon_agent_gen/data/schemas/providers/` (plus `hook-policy.v1.schema.json`), authenticate pinned zero-holdout fixtures via unconditional `SOURCES.json` SHA-256 verification, and keep `qmd_plugin` golden-identical.

#### Scenario: Every schema in `PROVENANCE.json` validates real emitted `v2.1.0` output and `artagon-qmd` stays golden-identical
- GIVEN the embedded `31/31` provider schemas and pinned zero-holdout `qmd_plugin` fixtures
- WHEN schema contract, provenance, and golden baseline tests execute offline
- THEN all `31/31` schemas SHALL validate emitted outputs, `SOURCES.json` digest checks SHALL pass, and `qmd_plugin` goldens SHALL match.

### Requirement: Canonical in-repo Python Tier-2+3 reference after harness-eval extraction
Repository architecture docs and native rules SHALL cite `packages/artagon-agent-gen` and `packages/artagon-eval-*` as the canonical in-repo Python Tier-2+3 references with zero stale external checkout paths.

#### Scenario: Architecture rules cite only the in-repo reference
- GIVEN `docs/python-architecture-rules.md`, `AGENTS.md`, and native rule files
- WHEN link and rule validators run via `make rules-check`
- THEN every referenced package path SHALL resolve inside this repository with zero broken links.

### Requirement: Hybrid AST Markdown, link, security, and schema linter (`agent-gen lint`)
`agent-gen lint` SHALL parse Markdown via `markdown-it-py`, emit text/JSON/SARIF reports, enforce `--provider-schemas` as a non-filterable prerequisite requiring all `31` non-symlink schemas, and report explicit `walk_report` skips while counting only examined decoded text.

#### Scenario: Directory lint enforces non-filterable provider schemas and reports skipped entries explicitly
- GIVEN a directory tree containing valid files, hardlinks, invalid UTF-8, and a tampered schema path with `--ignore` set
- WHEN `agent-gen lint` executes in text, JSON, and SARIF modes
- THEN tampered schemas SHALL fail closed regardless of `--ignore`, skipped entries SHALL be reported explicitly, and scanned counts SHALL include only examined text.

### Requirement: Hybrid `hook-policy/v1` IR emission and hardened Rust runtime delegation
Python hook commands SHALL bound serialized `hook-policy/v1` IR bytes to `MAX_POLICY_IR_BYTES` (`1 << 20`), validate Rust binaries with POSIX `symlink(7)`-accurate trust checks, strip metered env vars via `execve`/allowlisted `env`, and bind dispatchers at deployment time.

#### Scenario: Python enforces wire-size parity, POSIX symlink trust, and allowlisted env on Rust delegation
- GIVEN an over-limit `hook-policy/v1` IR, a Linux `0777` symlink to a trusted binary, a writable-dir hijack, and metered env markers
- WHEN `hooks compile`, `hooks pin`, and delegated dispatch execute
- THEN over-limit IR and writable-dir hijacks SHALL fail closed, trusted symlinks SHALL pass, and metered env markers SHALL never reach the Rust process.
