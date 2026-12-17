# Capability: agent-gen-cli

## MODIFIED Requirements

### Requirement: Workspace-integrated Tier-2+3 Python package with isolated sdist/wheel contract
`packages/artagon-agent-gen/` (`v2.1.0`/`v2.2.0`) SHALL coexist untouched prior to cutover alongside POSIX-only Rust `v3.0.0` workspace `rust/agent-gen-rs/` (`resolver = "3"`, Edition 2024, `rust-version = "1.95"`, `8` members + excluded `trybuild`/`fuzz`, single `Cargo.lock`) and sibling `rust/agent-gen-hooks-rs/`. Cutover transitions the Python console script while keeping root `scripts/agent-gen.py` stdlib-only and Python `3.9`-parseable.

#### Scenario: Independent sdist build and Python `3.9` launcher isolation
- GIVEN `packages/artagon-agent-gen/` coexisting with `rust/agent-gen-rs/` (`v3.0.0`, single `Cargo.lock`) and `rust/agent-gen-hooks-rs/`, a `PATH` containing a Python `agent-gen` script, and `scripts/agent-gen.py`
- WHEN `scripts/agent-gen.py` runs under Python `3.9` without vs with a verified `agent-gen 3.0.0` binary (`AGENT_GEN_BIN` or `rust/agent-gen-rs/target/release/agent-gen`)
- THEN cutover SHALL transition `packages/artagon-agent-gen/pyproject.toml`'s `agent-gen` console script so `PATH` never shadows Rust `3.0.0`, missing/mismatched binaries SHALL exit `2` with the 6-key JSON envelope (`--format json` / `-fjson`, stopping at `--`), and verified binaries SHALL execute via `os.execv` (`__main__`) or `subprocess.run` (`main(argv)`).

### Requirement: Strict FCIS layering and Tier-2+3 quality gates
During coexistence, `packages/artagon-agent-gen/` SHALL keep Python Tier-2+3 gates intact. `rust/agent-gen-rs/` SHALL enforce an `8`-member inward DAG (`core`, `ports`, `engine`, `dsl`, `fs`, `cli`, `testkit`, `xtask`, plus excluded `trybuild`/`fuzz`), `7` boundary ports, `clippy.toml` + `xtask purity`, `#![forbid(unsafe_code)]`, `#![deny(unreachable_pub)]`, `cargo-deny`, `>= 85%` coverage, and `ast-grep`.

#### Scenario: Tier-2+3 static, determinism, architectural, and branch-coverage gates pass
- GIVEN coexisting `packages/artagon-agent-gen/` (five inward layers `cli -> shell -> ports -> domain -> shims`, 13 workspace `import-linter` contracts) and Python `ast-grep` rules in `sgconfig.yml`
- WHEN `make gate REQUIRE_CODEX=1` and `scripts/check_branch_coverage.py` execute
- THEN every gate SHALL exit `0`, every `src/**/*.py` module SHALL have `<= 300` physical lines, `HarnessProfile` and compiled exports SHALL stay deterministic, and `covered_branches / num_branches` SHALL be `>= 0.85`.

#### Scenario: Rust `v3.0.0` static, DAG, per-crate purity, public-API, and branch-coverage gates pass
- GIVEN `rust/agent-gen-rs/` (`8` workspace members, `7` boundary ports, excluded `trybuild`/`fuzz`, `[profile.release] panic = "unwind"`) with per-crate `clippy.toml`, `deny.toml`, `xtask`, and Rust `ast-grep` rules
- WHEN `cargo fmt --check`, `cargo clippy --workspace --all-targets -- -D warnings`, `cargo deny check`, `xtask deps`, `xtask purity`, `cargo-public-api`, `cargo nextest`, `cargo llvm-cov --fail-under-regions 85`, nightly branch coverage (`>= 85%`), and `ast-grep` execute
- THEN every gate SHALL exit `0`, zero sibling edges SHALL exist among `engine`/`dsl`/`fs`, and `agent-gen-core`, `agent-gen-ports`, and `agent-gen-engine` SHALL remain pure zero-I/O with zero unauthorized `with_exposed` or `with_verified_grant` calls.

### Requirement: Preserved top-level CLI verb grammar, lazy subcommand groups, and root trust flags
`agent-gen` SHALL preserve `compile`, `check`, `validate`, `inspect`, `targets`, `schema [--ts]`, `lint`, `rules` (including `rule-gen/v2` workspace rules compiler), `mcp`, `skills`, `hooks`, and `plugins` (`command-gen/v1`, `rule-gen/v1`), using `clap` derive global trust/format groups plus hidden v2 aliases.

#### Scenario: All preserved agent/MCP verbs, `v2.1.0` groups, and root trust flags resolve cleanly
- GIVEN the `v3.0.0` `agent-gen` CLI binary (`clap` derive + `global = true` trust/format groups + `DomainParser<T>`)
- WHEN invocations run across `compile`, `check`, `validate`, `inspect`, `targets --format json`, `schema [--ts]`, `lint`, `rules`, `mcp`, `skills`, `hooks`, `plugins`, and global trust/format flags
- THEN `agent-gen --version` SHALL print `agent-gen 3.0.0`, `targets --format json` SHALL export the typed harness registry, hidden v2 aliases SHALL resolve cleanly, and invalid domain options SHALL exit `2` with redacted static summaries.

#### Scenario: Additive `v3.0.0` CLI commands, update lifecycle flags, and migration audit resolve cleanly
- GIVEN the `v3.0.0` CLI binary and a workspace containing specs, skills, rules, plugins, and optional non-trust config
- WHEN `agent-gen lint`, `rules`, `skills unpack`, `skills apm`, `hooks pin`, `--tool-groups`, `--dry-run`/`--diff`/`--stat`, `--prune`, `validate --migration-audit`, and `validate --provider-schemas` execute
- THEN `--dry-run` SHALL exit `0` with zero writes, `--migration-audit` SHALL inventory legacy `.py` specs and YAML 1.1 plain scalars without writes, and optional config files SHALL supply non-security defaults only.

### Requirement: Lazy cold-start CLI isolation and dual-channel output
While `packages/artagon-agent-gen/` coexists, Python SHALL keep `sys.modules` lazy isolation. In `v3.0.0`, `rust/agent-gen-rs/` (`agent-gen-cli`) SHALL serve `--version`/`--help` in `< 20 ms` median (zero async crates in `rust/agent-gen-rs/`; sibling `rust/agent-gen-hooks-rs/` owns async `hook-server`), pre-scan raw `argv` for `--format json`/`-fjson`, prioritize `NO_COLOR > FORCE_COLOR`, and route text via `TerminalSafe` + `anstream`.

#### Scenario: Clean-process `sys.modules` isolation and ANSI-free JSON across color env flags
- GIVEN coexisting Python subprocess invocations of `import artagon_agent_gen.cli.app`, `--help`, `--version`, and JSON subcommands under `FORCE_COLOR=1`, `NO_COLOR=1`, and `CLICOLOR_FORCE=1`
- WHEN `sys.modules`, `stdout`, and `stderr` are captured
- THEN forbidden lazy modules SHALL stay absent from `sys.modules` and `--format json` `stdout` SHALL parse as ANSI-free JSON while `structlog` stays on `stderr`.

#### Scenario: Rust `v3.0.0` fast cold-start isolation and ANSI-free dual-channel output across color env flags
- GIVEN the release `rust/agent-gen-rs/` `agent-gen` binary run under `FORCE_COLOR=1`, `NO_COLOR=1`, and both set
- WHEN 50 fresh processes time `--version` and `--help`, and valid + malformed invocations run in JSON and text modes
- THEN `--version` and `--help` medians SHALL be `< 20 ms` with zero async crates in `rust/agent-gen-rs/` `cargo tree`, `--format json` `stdout` SHALL emit one ANSI-free 6-key JSON document, and text output SHALL route through `TerminalSafe` + `anstream` with `NO_COLOR > FORCE_COLOR`.

### Requirement: Unified `ExitCode(IntEnum)` with crash-from-drift separation
All `agent-gen` commands SHALL map exits via `#[repr(u8)] ExitCode` (`Ok=0`, `Validation=2`, `Policy=3`, `PathSafety=4`, `IoConfig=5`, `TrustDenied=6`, `Drift=10`, `Internal=70`, `Interrupted=130`). `DomainError` MUST carry `FailureExitCode`, closed `ReasonCode` (`27` + `dsl_unsupported`), static message, non-secret `details`, and `Error::source() == None`. `panic = "unwind"` SHALL support panic-to-`70` and `SIGINT`-to-`130`.

#### Scenario: Drift exits `10` while unexpected internal exceptions exit `70` cleanly
- GIVEN drifted artifacts, a release-binary forced panic carrying `SENTINEL_9f3c`, and a `SIGINT` delivered between multi-file writes
- WHEN `check`, the release panic harness, and interrupted `compile` execute
- THEN drift checks SHALL exit `10` with zero writes, panics SHALL exit `70` with zero secret or backtrace leaks, and `SIGINT` SHALL remove staged temp files, preserve committed receipts, and exit `130`.

### Requirement: Breaking `agent-gen/v2` wire schema and required discriminator tags
Bundle specs SHALL require `agent-gen/v2` (`skill-gen/v1`, `command-gen/v1`, `rule-gen/v1`, `rule-gen/v2`, `plugin-gen/v2`) with closed enums, mandatory tags, `#[serde(deny_unknown_fields)]`, and non-boolean ints. `RoleBody` SHALL support `markdown`, `structured`, `template`, and confined `kind: "file"`. `serde`/`schemars` derives SHALL stay on private Wire DTOs in `agent-gen-engine` lowered into `serde`-free core ADTs.

#### Scenario: Untagged `RoleBody` and `agent-gen/v1` specs fail closed in schema and Pydantic validation
- GIVEN coexisting Python validation of an `agent-gen/v1` spec, an untagged `RoleBody`, and a numeric `Literal[1]` given `True`
- WHEN validated via Draft 2020-12 JSON Schema and Python `agent-gen validate`
- THEN each invalid input SHALL fail closed with `ExitCode.VALIDATION` (`2`).

#### Scenario: Untagged `RoleBody`, `agent-gen/v1`, and `file` bodies fail closed in Rust Wire DTO and schema validation
- GIVEN `agent-gen/v1`, untagged `RoleBody`, unknown `HookBundle` fields, `format_version: true`, a valid confined `kind: "file"` body, and an escaping `../escape.md` body
- WHEN decoded through `agent-gen-engine` (`formats/`) Wire DTOs and Draft 2020-12 schemas
- THEN invalid schema/union inputs SHALL exit `2`, escaping file bodies SHALL exit `4`, valid confined `file` bodies SHALL decode cleanly, and error `details` SHALL carry non-secret coordinates with zero secret echoes.

### Requirement: Fail-closed executable trust and TOCTOU-free Python DSL loading
Coexisting Python SHALL preserve TOCTOU-free `.py` loading. In `v3.0.0`, `DynamicDsl`, `BundledHooks`, and `ProjectStdioMcp` SHALL require generative `TrustToken<'run, C>` minted strictly via CLI-only `trust-mint`. Hook pins SHALL be user-scope only (`--hook-allowlist`, default `$XDG_CONFIG_HOME/agent-gen/trust.toml`, `0o600`, exit `6` on project pins) paired with `hooks pin`. `.ts` replaces `.py` (`6/dsl_unsupported`).

#### Scenario: Untrusted DSL, poisoned `.pyc`, and self-attested trust keys fail closed
- GIVEN coexisting Python invoked on untrusted `.py`, poisoned `__pycache__/*.pyc`, untrusted project stdio MCP, and self-attested `allow_bundled_hooks: true`
- WHEN Python `agent-gen` loads or compiles each input
- THEN untrusted DSL and project stdio MCP SHALL exit `6`, trusted DSL SHALL never execute `.pyc`, and self-attested trust keys SHALL exit `2`.

#### Scenario: Untrusted TS-DSL, legacy `.py` specs, project-scope hook pins, and self-attested trust keys fail closed
- GIVEN untrusted `.ts`, legacy `.py` (beside `agents.yaml`), untrusted project stdio MCP, a project-scope `--hook-allowlist`, `allow_bundled_hooks: true`, and `agent-gen hooks pin --write`
- WHEN `v3.0.0` `agent-gen` processes each input
- THEN untrusted `.ts`/stdio MCP/project-scope pins SHALL exit `6`, legacy `.py` SHALL exit `6` (`dsl_unsupported`) without fallback, self-attested trust keys SHALL exit `2`, and `hooks pin --write` SHALL record a `0o600` user-scope SHA-256 pin.

### Requirement: Confined `dir_fd` I/O, structural TOML ownership, and zero-leak redaction
POSIX-only `agent-gen-fs` SHALL validate root ancestors (`check_root_ancestors`, allowing Darwin `/tmp`/`/var`/`/etc`), pin `(st_dev, st_ino)`, and enforce `openat` (`O_DIRECTORY|O_NOFOLLOW|O_CLOEXEC`), `st_dev == root_dev`, `O_NONBLOCK`, `S_ISREG`, `st_nlink == 1`, depth-64 walk, `<= 0o600` clamp, and D145 collisions. Off-worktree `File::try_lock()` locks guard CAS batches; TOML uses `toml_edit`; `.jsonc` exits `5`.

#### Scenario: Confinement attacks, TOML marker smuggling, `jsonc` merge, and secret canaries fail closed safely
- GIVEN ancestor/intra-sandbox symlinks, mount crossings, FIFOs, hardlinks, depth-100 dirs, D145 collisions, concurrent CAS updates, unmanaged TOML `nan`/multiline vs smuggled markers, sibling `.jsonc`, `--prune`, and `SENTINEL_9f3c` canaries
- WHEN `agent-gen` validates, checks, initializes, prunes, or merges each fixture
- THEN confinement attacks SHALL exit `4`, `.jsonc`/overwrite/smuggled markers SHALL exit `5`, off-worktree locks SHALL leave git worktrees free of `.lock` files, valid unmanaged TOML bytes SHALL remain identical, and zero `SENTINEL_9f3c` substrings SHALL leak.

### Requirement: Pure `agentskills.io` naming, sidecar, compliance scanner, and APM models
`agent-gen-core` SHALL provide pure `std` ADTs for 3-tier `SkillName<Spec|Portable|Upload>` (`icu_normalizer`), `SkillLicense` (`spdx`), `SkillFrontmatterSpec`, `OpenAiSkillSidecar`, `SkillBundle`, 4-profile compliance, Glassworm/secret scanners (`regex::RegexSet` with `!starts_with("sk-ant-")`), and APM v1/v2/v4 (`semver`, `jiff`). Frontmatter `AmbiguousScalar` failures MUST NOT abort raw-source security/link scans.

#### Scenario: Multi-profile skill validation rejects hidden-Unicode smuggling, leaked secrets, and invalid upload names
- GIVEN skills across `spec`, `portable`, `upload`, and `artagon` with `U+E0001`/`U+202E`, secrets vs `${VAR}`, `claude-helper` under `upload`, `501` files, invalid APM inputs, and `enabled: yes` alongside a body `U+E0001` tag
- WHEN `agent-gen-core` and `agent-gen-engine` validate compliance
- THEN hidden Unicode, secrets, and reserved upload names SHALL emit `ERROR`, `${VAR}` SHALL pass, invalid union/APM inputs SHALL exit `2`, and `enabled: yes` SHALL report BOTH `AmbiguousScalar` AND the body Glassworm `ERROR` in one pass.

### Requirement: Pure command, rule, 8-format plugin manifest, marketplace, and bundle models
`agent-gen-core` SHALL provide pure `std` ADTs for `CommandBundle`, `RuleActivation` + `RuleBundle` (`rule-gen/v1`, `rule-gen/v2` workspace rules + Codex exec-policy, `ByteCap<24_000>` Antigravity cap), `PluginManifestSpec` (`7` defaults + opt-in `gemini-extension.json`), `MarketplaceSource`, `MarketplaceSpec`, and extended `PluginBundle`.

#### Scenario: Untagged unions, oversized Antigravity rules, and self-attested plugin hook trust fail closed
- GIVEN untagged `RuleActivation`/`MarketplaceSource`, `24,000` vs `24,001`-byte Antigravity rules, `PathGlob("a/**")` cases, `GitHubMarketplaceSource` valid vs `..`, `PluginManifestSpec`, extended `PluginBundle`, and `allow_bundled_hooks: true`
- WHEN `agent-gen-core` and `agent-gen-engine` validate and project each input
- THEN untagged unions, `24,001`-byte rules, invalid `..` identifiers, and self-attested trust SHALL fail closed, while valid `PathGlob`, extended `PluginBundle`, and `7`/`8`-manifest emissions SHALL pass.

### Requirement: Confined skill emitters and safe stdlib archive packer/unpacker
`agent-gen-fs` (`ArchivePort`) and `agent-gen-engine` SHALL emit `SKILL.md`, `skills/<name>/agents/openai.yaml`, `apm.yml`, `apm.lock.yaml`, and `apm.exports.json` via `WriteRoot`, exposing `skills unpack`, `skills apm`, filtered `skills pack`, and multi-target `skills validate`. Archives SHALL use `zip 9.9.0` (`validate_header_consistency`, `Stored`/`Deflated`, CRC) and `flate2::MultiGzDecoder` + `tar` with stream caps and PAX checks.

#### Scenario: Adversarial skill archives fail closed without writing outside the confined root
- GIVEN `.zip`/`.tar.gz` fixtures with traversal, header mismatch, encryption, forbidden config/hook filenames, trailing gzip/TAR bombs, `10,001`-entry / `31 MiB` bombs, `GNU.sparse.*` vs benign `SCHILY.xattr.*`, and symlink/FIFO/hardlink entries
- WHEN `agent-gen-fs` unpacks each archive against a confined root without calling `unpack_in`
- THEN traversal/links/sparse/D145 cases SHALL exit `4`, forbidden/encrypted/bomb cases SHALL exit `3`, header/CRC/trailing-gzip cases SHALL exit `2`, zero partial/escaped files SHALL remain, and valid modes SHALL clamp to `0o755` under `scripts/` and `0o644` elsewhere.

#### Scenario: Confined `skills unpack`, `skills apm`, filtered upload `pack`, multi-dir `validate`, and portable `openai.yaml` succeed
- GIVEN a multi-skill tree containing `evals/`, a `sidecar` spec, an APM spec, and a valid skill archive
- WHEN `skills unpack`, `skills apm`, `skills pack --profile upload`, `skills compile`, and multi-dir `skills validate` execute
- THEN `skills pack --profile upload` SHALL exclude `evals/**` by default while honoring `--exclude`/`--prefix`, `skills compile` SHALL emit `skills/<name>/agents/openai.yaml`, and all commands SHALL succeed cleanly.

### Requirement: Operator-trust hook emitters and command, rule, and 8-manifest plugin emitters
`agent-gen-engine` (`emit/`) SHALL emit hooks for `claude`, `codex`, `copilot`, `antigravity`, `kimi`, and `grok` requiring `TrustToken<'_, BundledHooks>` (`--allow-bundled-hooks` or user-scope SHA-256 pin), delegating policy execution to `rust/agent-gen-hooks-rs/`. It SHALL exit `3/portable_hooks_forbidden` on `agent_skills` first, keep `claude`-only `fail_closed: true`, and emit commands, rules, `8` manifests, and marketplaces.

#### Scenario: Untrusted hooks exit `6`, portable-bundle hooks exit `3`, and trusted hooks emit schema-valid configs
- GIVEN `HookBundle` specs (`fail_closed: true` and `false`) across all `6` hook targets + `agent_skills`, tested untrusted, with project-scope vs user-scope SHA-256 pins, and with `--allow-bundled-hooks`, plus command and rule bundles
- WHEN `agent-gen hooks compile`, `hooks pin`, `rules compile`, and `plugins compile` execute
- THEN `agent_skills` SHALL exit `3` before trust checks, untrusted/project-scope pins SHALL exit `6` with zero writes, `fail_closed: true` SHALL succeed on `claude` and exit `3` on the other 5 targets, and valid bundles SHALL emit schema-valid artifacts.

### Requirement: Extended MCP and agent harness emitters
`agent-gen-core` SHALL maintain one `const HarnessDescriptor` `15`-harness registry (`harness_table!`, `5` aliases, `11` agents, `12` standalone MCP providers, `6` hooks, `7+1` manifests, `Cao` `InlineOnly`). `v3.0.0` SHALL unify all `11` agents and `12` MCP providers, back JSON MCP with `DataDrivenJsonMcpEmitter`, and configure fleet policy via `McpToolGroupsCatalog` (`--tool-groups`).

#### Scenario: Extended MCP providers and extended agent targets enforce harness-specific wire and safety constraints
- GIVEN canonical bundles targeting all `15` profiles, extended MCP providers, `--tool-groups`, Windsurf (`100` vs `101` tools, project scope), OpenCode sibling `.jsonc`, NTM byte caps, and `Cao` `InlineOnly`
- WHEN `agent-gen mcp sync`/`check`/`init` and `agent-gen compile`/`check` run
- THEN `DataDrivenJsonMcpEmitter` SHALL emit provider-correct URL keys, Windsurf SHALL reject project scope and `101` tools with `3`, OpenCode SHALL reject sibling `.jsonc` with `5`, and all `11` agent targets and `12` MCP providers SHALL round-trip with `check` exit `0`.

### Requirement: `31/31` verbatim schema provenance, emitted-artifact coverage, and `plugins/artagon-qmd` cutover
`agent-gen-engine` and `agent-gen-cli` SHALL embed all `31/31` vendored Draft 2020-12 schemas (`packages/artagon-agent-gen/src/artagon_agent_gen/data/schemas/providers/`, `PROVENANCE.json`) behind default-on Cargo feature `provider-schemas` over `jsonschema 0.64.1` (offline `Retrieve` allowlist), exposed via `lint`/`validate --provider-schemas`. Pinned zero-holdout `qmd_plugin` fixtures SHALL pass `agent-gen check` offline.

#### Scenario: Every schema in `PROVENANCE.json` validates real emitted `v2.1.0` output and `artagon-qmd` stays golden-identical
- GIVEN coexisting Python with all `31` entries in `packages/artagon-agent-gen/src/artagon_agent_gen/data/schemas/providers/PROVENANCE.json` and pinned `packages/artagon-agent-gen/tests/fixtures/upstream/qmd_plugin/`
- WHEN `test_schema_contracts.py`, `test_upstream_fixture_provenance.py`, and `test_golden_v1_baseline.py` run offline
- THEN all `31/31` schemas SHALL match `PROVENANCE.json` SHA-256 digests with offline `$ref` resolution and `qmd_plugin` goldens SHALL match byte-for-byte.

#### Scenario: Embedded `31/31` schemas validate real `v3.0.0` output offline and pinned `qmd_plugin` passes full verification
- GIVEN all `31` entries in `PROVENANCE.json`, negative hash-tamper/missing-helper fixtures, and pinned `packages/artagon-agent-gen/tests/fixtures/upstream/qmd_plugin/agent-gen/agents.yaml`
- WHEN the offline Rust schema suite, `agent-gen validate --provider-schemas`, and release `agent-gen check` run offline
- THEN all `31/31` SHA-256 digests and `$ref` edges SHALL match `PROVENANCE.json`, tamper/missing-helper fixtures SHALL fail closed, `agent-gen --version` SHALL print `agent-gen 3.0.0`, and pinned `qmd_plugin` checks SHALL exit `0`.

### Requirement: Hybrid AST Markdown, link, security, and schema linter (`agent-gen lint`)
In `v3.0.0`, `agent-gen-engine` (`lint/`) SHALL upgrade `agent-gen lint` from Python `markdown-it-py` to Rust `pulldown-cmark 0.13.6` (`DocIndex`/`LinkGraph` with exact `Span`s), suppressing code-block pseudo-links, scanning raw source for Glassworm and `regex::RegexSet` secrets, auto-detecting all 5 families with stable rule IDs, `--strict-links`, `text|json|sarif`, non-filterable `--provider-schemas`, and `WriteRoot` `--fix`.

#### Scenario: Directory lint enforces non-filterable provider schemas and reports skipped entries explicitly
- GIVEN a directory tree containing valid files, hardlinks, invalid UTF-8, and a tampered schema path with `--ignore` set
- WHEN `agent-gen lint` executes in text, JSON, and SARIF modes
- THEN tampered schemas SHALL fail closed regardless of `--ignore`, skipped entries SHALL be reported explicitly, and scanned counts SHALL include only examined text.

#### Scenario: Unified `agent-gen lint` suppresses code-fence false positives, enforces rule controls across all `5` families, emits SARIF, and applies safe `--fix`
- GIVEN skill, agent, rule, command, plugin, and Markdown fixtures containing code-fence pseudo-links, broken links/anchors, `U+E0001` inside fences and alongside `AmbiguousScalar`, and CRLF endings
- WHEN `agent-gen lint`, `--strict-links`, `--select`/`--ignore`/`--deny`/`--warn`/`--allow`, `--format sarif`, `--provider-schemas`, and `--fix` run
- THEN code-fence pseudo-links SHALL emit zero `link-missing`, `--strict-links` SHALL fail closed with exact 1-based `Span`s, SARIF and non-filterable `31/31` `--provider-schemas` checks SHALL pass, and `--fix` SHALL normalize CRLF atomically via `WriteRoot`.

## ADDED Requirements

### Requirement: Visibility-hidden third-party crate reuse with zero public API leakage
`agent-gen-core` SHALL privately wrap crates (`thiserror` without `source`, `secrecy`+`zeroize` via `private::SecretStorage`, `camino`, `url`, `semver`, `spdx`, `icu_normalizer`+`icu_casemap`, first-party `PathGlob`, `Sha256Digest`, `jiff`, `Arc<BTreeMap>`), while `agent-gen-engine` wraps `similar` and `base64`. Public APIs of `ports` and `core` (`cargo-public-api`) MUST expose only `core`/`alloc`/`std`/`agent_gen_*`.

#### Scenario: `cargo-public-api` and leak-canary checks confirm zero foreign type or trait leakage
- GIVEN `agent-gen-ports` and `agent-gen-core` public API surfaces plus a leak-canary self-test
- WHEN `cargo-public-api` audits all public items, trait bounds, associated types, and re-exports
- THEN zero third-party paths SHALL appear in any public signature.

### Requirement: Compile-time security proofs for secrets, scopes, trust, and split roots
`agent-gen-core` and `agent-gen-ports` SHALL enforce: (1) `SecretOrRef<EnvRefOnly>` + `WriteTarget<EnvRefOnly>`; (2) `Redacted<T: Redactable + ?Sized>` over `<T as private::SecretStorage>::Storage` with `pub(super) struct Seal(())`, `ScopeProof`, and leak-hygiene `with_exposed<R: NonSecret>`; (3) CLI-only `trust-mint` `TrustToken<'run, C>`; and (4) `ReadRoot`/`WriteRoot` + `WritableScope`.

#### Scenario: Workspace-excluded `trybuild` compile-fail fixtures reject every security-boundary violation
- GIVEN a workspace-excluded `trybuild` crate compiled without `trust-mint` attempting literal secrets in `McpConfig<Project>`, unsealing `Redacted<str>` without `ScopeProof`, minting `TrustToken` outside CLI, writing `AdminScope`, or writing via `&dyn ReadRoot`, plus an authorized lifetime-escape fixture
- WHEN both isolated `trybuild` suites execute
- THEN every negative fixture SHALL fail to compile for the intended type, visibility, or lifetime error while its positive sibling compiles cleanly.

### Requirement: `TerminalSafe` sanitization and terminal-safe JSON stdout
Every untrusted string, diff, preview, path, and argv echo written to text `stdout` AND `stderr` MUST pass through `TerminalSafe` (`anstream`, `NO_COLOR > FORCE_COLOR`), escaping `\`, C0 (except LF/TAB), DEL, C1, OSC-52/ESC, bidi, zero-width, Unicode Tags, variation selectors, and `U+2028`/`U+2029`. JSON `stdout` MUST escape BMP codepoints as `\uXXXX` and astral codepoints as RFC 8259 UTF-16 surrogate pairs.

#### Scenario: OSC-52, C1, bidi, and astral invisible payloads are neutralized in text `stdout`, text `stderr`, and JSON `stdout`
- GIVEN a drifted artifact and dry-run preview containing OSC-52, C1 CSI, bidi override, zero-width joiner, and Unicode Tag `\u{e0001}`
- WHEN `agent-gen check` and `agent-gen mcp sync --dry-run` run in text and JSON modes
- THEN zero raw control/ESC/C1/bidi/zero-width/Tag codepoints SHALL appear in output, and JSON `stdout` SHALL emit valid RFC 8259 UTF-16 surrogate pairs (`\uDB40\uDC01`) round-tripping via `serde_json::from_str`.

### Requirement: Hardened YAML, NaN-safe TOML, and strict JSON facades
`agent-gen-engine` (`formats/`) SHALL parse YAML via `serde-saphyr 2.2.0` (`max_aliases: 0`, `max_anchors: 0`, banning `serde_yaml`/`serde_yml`/`include`/`include_fs`), `granit_parser::Parser` rejecting all 7 D5 YAML 1.1 classes, and a zero-dep LF `---` scanner. TOML merges SHALL use TOML 1.0 `toml_edit` preserving unmanaged bytes/NaNs. JSON SHALL use `serde_json/raw_value` (`depth <= 64`, post-unescape dup checks, `WideInt`).

#### Scenario: Enumerated D5 YAML scalars, YAML aliases, post-unescape JSON duplicates, deep `&RawValue` nesting, wide ints, and unmanaged TOML NaNs behave deterministically
- GIVEN unquoted YAML covering all 7 D5 `AmbiguousScalar` classes and anchors/aliases, JSON with post-unescape duplicate keys, depth `65`, `1e400`, and `18446744073709551616`, and TOML with unmanaged `x = nan` and multiline strings
- WHEN `agent-gen-engine` (`formats/`) parses and merges each fixture
- THEN every invalid YAML/JSON fixture SHALL exit `2` with non-secret coordinates and zero secret echoes, `WideInt` SHALL round-trip losslessly, and unmanaged TOML NaNs and multiline strings SHALL remain byte-identical.

### Requirement: Bounded `minijinja` sandbox template facade
`agent-gen-engine` (`template/`) SHALL render via `minijinja 3.1.0` (`default-features = false`, `builtins`/`fuel`/`loop_controls`/`multi_template`/`std_collections`/`adjacent_loop_items`; `debug` banned in `deny.toml`, `path_loader`/`set_loader` in `clippy.toml`), using `SyntaxConfig::builder()`, `env.remove_global("debug")`, `Strict`, `MAX_FUEL`, `set_recursion_limit(64)`, `CappedWriter`, and `add_template_owned` `ReadRoot` partials.

#### Scenario: Template memory bombs and `debug()` fail closed cleanly while Jinja2 builtins and partials work
- GIVEN templates with Jinja2 filters/loops, memory/capture bombs, `{{ debug() }}`, undeclared variables, and valid `mcp_tool`/`skill_ref` calls with bounded `{% include %}` partials
- WHEN rendered directly and under a Linux external `RLIMIT_AS` ceiling
- THEN valid templates SHALL match Jinja2 whitespace parity, memory bombs SHALL exit `2/template_render_error` (`OutOfFuel`, never OOM-killed), `debug()` SHALL exit `2`, and undeclared variables SHALL name `undeclared_vars` cleanly.
