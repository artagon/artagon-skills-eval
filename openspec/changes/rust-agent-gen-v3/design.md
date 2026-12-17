# Design: `artagon-agent-gen` `v3.0.0` — Cohesive 8-Crate Workspace, Compile-Time Security Proofs, Flexible CLI, and TypeScript-First DSL

> **Monorepo Reconciliation Note (imported from `artagon-scripts@02361f63`):** Rebased to this polyglot monorepo (`packages/artagon-agent-gen/`, `rust/agent-gen-rs/`, `scripts/agent-gen.py`). **Decision D7 is superseded** by `openspec/specs/hook-policy-rust-runtime/spec.md` (`rust/agent-gen-hooks-rs/`, already imported and live). The zero-async/TLS/HTTP/OTLP crate ban applies **strictly to `rust/agent-gen-rs/`** (sibling `rust/agent-gen-hooks-rs/` owns async `hook-server`). Workspace native-rule compilation (`rule-gen/v2` via top-level `agent-gen rules`) is owned by Epic `E2` (`add-workspace-rules-compiler`) and must be preserved in `v3.0.0`. All `32/32` roadmap tasks remain unchecked (`Status: not run`).


## Context

`artagon-agent-gen` `v2.1.0` ([`packages/artagon-agent-gen/`](../../../packages/artagon-agent-gen/), baseline commit `f2638719`, specified in [`openspec/specs/agent-gen-cli/spec.md`](../../specs/agent-gen-cli/spec.md)) enforces a 5-layer Functional Core, Imperative Shell (FCIS) architecture in Python `>=3.12` across `15` harnesses, `11` (`9+2`) agent targets, `12` (`6+6`) standalone MCP providers, `6` hook targets, `8` plugin manifest formats (`7` default + `1` opt-in), `agentskills.io`/APM compliance, POSIX confined `dir_fd` I/O, and `31/31` verbatim vendored Draft 2020-12 provider schemas (`packages/artagon-agent-gen/src/artagon_agent_gen/data/schemas/providers/PROVENANCE.json`).

This design incorporates both the Stage 2 5-agent adversarial review and the **Round 2 9-agent cross-model adversarial review** (`43` ground-truth-verified findings across Anthropic, OpenAI, and Google reviewers) into `artagon-agent-gen` `v3.0.0` at `rust/agent-gen-rs/` (explicitly authorized side-by-side POSIX workspace; `packages/artagon-agent-gen/` Python `v2.1.0` stays unmodified through Phase 6 and delegates via a thin Python `3.9`-parseable launcher verifying `agent-gen 3.0.0` at Phase 7 cutover).

Five core architectural pillars govern the workspace:

1. **Cohesive `8`-Member `std` Workspace & `7`-Port Architecture (NO `#![no_std]`):** `rust/agent-gen-rs/` (`resolver = "3"`, Edition 2024, `workspace.package.rust-version = "1.95"` verified in CI via `+1.95` without hard-pinning `1.95` in `rust-toolchain.toml` so local `1.96.0` works cleanly, `[profile.release] panic = "unwind"`, POSIX-only Linux `ext4` + macOS `APFS`) consolidates pure deterministic logic (`formats/`, `template/`, `lint/`, `emit/`, `app/`) inside zero-I/O `agent-gen-engine` behind `7` genuine boundary ports in `agent-gen-ports`. Per-crate `clippy.toml` + `cargo xtask purity` enforce zero FS/env/net/process I/O mechanically; `cargo xtask public-api` wraps `cargo-public-api` scoped to `agent-gen-ports` and `agent-gen-core` security/error modules.
2. **Sound Compile-Time Security & Capability Discipline:** Four high-severity runtime invariants become compile-time proofs (`SecretOrRef<EnvRefOnly>` + `WriteTarget<EnvRefOnly>`, `Redacted<str>`/`Redacted<[u8]>` via `private::SecretStorage` + defined `ScopeProof<'a>` + leak-hygiene audit, CLI-only `trust-mint` generative `TrustToken<'run, C>` with `pub(super) struct Seal` and private latch, split `ReadRoot`/`WriteRoot` + `WritableScope`), verified by workspace-excluded `tests/trybuild-compile-fail`, per-crate non-CLI checks, and `xtask purity` AST bans.
3. **Reuse Audited Libraries for Both Parsing and Serialization:** Adopt hardened libraries across the full data pipeline — `serde_json 1.0.154` (custom UTF-16 surrogate-safe `Formatter`), `toml_edit 0.22.27` (`DocumentMut`), Spike 0B-benchmarked `serde-saphyr 2.2.0` serializer (with small custom YAML fallback only if Byte-Parity Mode requires it), `zip 9.9.0` (`validate_header_consistency()`), unified `icu_normalizer` + `icu_casemap` `2.4.0`, `similar 3.1.2`, and `base64 0.22.1`.
4. **Zero-Leak Diagnostics, Actionable Structural Spans & Full Terminal Hygiene:** Never use `#[from]`/`#[source]` or `source` fields on foreign errors, never call `serde_json::Error::to_string()`, populate non-secret structural coordinates (`file`, `line`, `column`, `field_path`, `undeclared_vars`) in `DomainError.details`, route ALL `--format text` `stdout` AND `stderr` through `TerminalSafe` + `anstream 1.0.0`, and encode astral invisible/Tag/variation-selector scalars as RFC 8259 §7 UTF-16 surrogate pairs in JSON.
5. **100% Synchronous Binary (`< 20 ms` Cold Start) & Strictly Additive 6-Domain Flexible CLI:** Zero async/TLS/HTTP/OTLP dependencies in `v3.0.0` (persistent hook daemon cleanly deferred to follow-up OpenSpec change `rust-agent-gen-hook-server`); unified `11` agents / `12` standalone MCP targets on single-source `const HarnessDescriptor`, all `6` TS-DSL `define*` helpers wired across all `5` CLI domains behind default-on `ts-dsl`, unified `agent-gen lint` with default-on embedded `31/31` `provider-schemas`, user-scope `--hook-allowlist` + `hooks pin`, and first-class skills/plugins/update commands.

---

## Approach

### 1. Cohesive `8`-Member Cargo Workspace, `7`-Port Inventory & Normative FCIS Dependency Table

The workspace at `rust/agent-gen-rs/` (`resolver = "3"`, Rust Edition 2024, `workspace.package.rust-version = "1.95"`, single `Cargo.lock`, POSIX-only) contains **`8` workspace members** plus **`2` workspace-excluded packages** (`exclude = ["tests/trybuild-compile-fail", "fuzz"]`):

```mermaid
flowchart TD
    CLI["agent-gen-cli [L5 Bin]<br/>(clap 4.6 derive + anstream + annotate-snippets + TerminalSafe + trust-mint + signal-hook)"]
    ENG["agent-gen-engine [L3 Pure Zero-I/O]<br/>(formats/ + template/ + lint/ + emit/ + app/)"]
    DSL["agent-gen-dsl [L4 Optional feature: ts-dsl]<br/>(DslEnginePort: oxc 0.137 + rquickjs 0.15 loader)"]
    FS["agent-gen-fs [L4 POSIX-Only OS Adapter]<br/>(rustix 1.1.6 openat CAS + zip 9.9 + flate2 + tar + env/git)"]
    PORTS["agent-gen-ports [L2 Zero-3P Ports]<br/>(7 boundary traits)"]
    CORE["agent-gen-core [L1 Pure std Core]<br/>(private 3P newtypes, closed ADTs, 4 security proofs, const HarnessDescriptor)"]
    TEST["agent-gen-testkit [Dev]<br/>(pure core+ports fakes, proptest strategies, shared 31/31 schema harness)"]
    XTASK["xtask [Tooling]<br/>(deps, purity, public-api, bench-coldstart, verify-coverage)"]

    CLI --> ENG
    CLI -. "feature = ts-dsl (default-on)" .-> DSL
    CLI --> FS
    CLI --> PORTS
    CLI --> CORE
    ENG --> PORTS
    ENG --> CORE
    ENG -. "dev-dep" .-> TEST
    DSL --> PORTS
    DSL --> CORE
    FS --> PORTS
    FS --> CORE
    PORTS --> CORE
    TEST --> PORTS
    TEST --> CORE
```

#### Normative Crate Dependency Table (`cargo xtask deps` Single Source of Truth)

`cargo xtask deps` validates **normal** and **dev** workspace edges independently (normal edges never depend on `agent-gen-testkit`) and runs per-crate `cargo check --locked -p <crate>` for every non-CLI crate so Cargo `--workspace` feature unification can never mask an unauthorized `trust-mint` call:

| # | Workspace Member | Layer / Role | Allowed Normal Workspace Deps | Allowed Dev Workspace Deps |
| --- | --- | --- | --- | --- |
| 1 | `agent-gen-core` | L1 Pure `std` Core | none (`trust-mint` feature allowed **ONLY** from `agent-gen-cli`; no `test-trust-mint` on `testkit`) | none |
| 2 | `agent-gen-ports` | L2 Zero-3P Boundary Ports | `agent-gen-core` | none |
| 3 | `agent-gen-engine` | L3 Pure Zero-I/O Engine (`formats/`, `template/`, `lint/`, `emit/`, `app/`) | `agent-gen-core`, `agent-gen-ports` | `agent-gen-testkit` |
| 4 | `agent-gen-dsl` | L4 Optional TS-DSL Adapter (`ts-dsl`, default-on) | `agent-gen-core`, `agent-gen-ports` | `agent-gen-testkit` |
| 5 | `agent-gen-fs` | L4 POSIX-Only Confined FS & Archive Adapter | `agent-gen-core`, `agent-gen-ports` | `agent-gen-testkit` |
| 6 | `agent-gen-cli` | L5 Binary Composition Root (`agent-gen`) | `agent-gen-core` (`trust-mint`), `agent-gen-ports`, `agent-gen-engine` (optional `provider-schemas`), `agent-gen-fs`, optional `agent-gen-dsl` (`feature = "ts-dsl"`) | `agent-gen-testkit` |
| 7 | `agent-gen-testkit` | Dev Fakes, Strategies, Shared `31/31` Schema Harness & Test I/O Helpers | `agent-gen-core`, `agent-gen-ports` (dev consumer crate hosting test-only golden-file, Linux `RLIMIT_AS`, and `tsc` subprocess helpers called by `agent-gen-engine/tests/*.rs` under `clippy --all-targets`; binary E2E tests live in `agent-gen-cli/tests/**`) | none |
| 8 | `xtask` | Workspace Automation & Gates (`.cargo/config.toml` alias) | none (uses `cargo_metadata`, `std::process::Command`) | none |

- **Workspace-excluded packages (`[workspace] exclude = ["tests/trybuild-compile-fail", "fuzz"]`):**
  - `tests/trybuild-compile-fail`: isolated external crate invoking `trybuild 1.0.126` against `agent-gen-core` via path dependency **without** `trust-mint` (so `--workspace` feature unification from `agent-gen-cli` never leaks `with_verified_grant` into negative mint tests), plus a separate targeted test package/harness exercising generative `'run` lifetime escape under authorized minting.
  - `fuzz`: `cargo-fuzz` targets over YAML, JSON, TOML, frontmatter, archive, and TS-DSL parsers.

#### Cargo Feature Matrix (`agent-gen-cli` & `agent-gen-engine`)

| Crate | Feature | Default? | Forwarding / Effect |
| --- | --- | :---: | --- |
| `agent-gen-cli` | `ts-dsl` | **yes** | Enables optional dependency `dep:agent-gen-dsl`; disabling (`--no-default-features --features provider-schemas`) cleanly builds P0 without TS-DSL (Spike 0A No-Go profile). |
| `agent-gen-cli` | `provider-schemas` | **yes** | Forwards `agent-gen-engine/provider-schemas`, embedding compressed `31/31` vendored Draft 2020-12 schemas (~25 KiB gzipped) for runtime `lint --provider-schemas` and `validate --provider-schemas`. |
| `agent-gen-cli` | `dynamic-completions` | no | Enables `clap_complete/unstable-dynamic` off the hot path; default builds use stable static completion generation only. |
| `agent-gen-core` | `trust-mint` | no | Exposes `with_verified_grant`; permitted **exclusively** on `agent-gen-cli` (asserted by `xtask deps` + per-crate non-CLI checks + `xtask purity` AST ban). |

#### Complete `agent-gen-ports` Trait Inventory (Exact `7` Genuine Boundary Traits, Zero Third-Party Deps)

1. `ConfinedFs` — opens/pins `ReadRoot` and `WriteRoot` handles via POSIX `dir_fd` with `check_root_ancestors` and off-worktree cooperating lockfiles.
2. `ReadRoot` — read-only root handle (`id`, `list_regular_files`, `read_snapshot`, `read_confined_source`).
3. `WriteRoot: ReadRoot` — mutating root handle (`verify_batch_preconditions`, `write_atomic_cas`, `remove_orphan_cas`).
4. `ArchivePort` — deterministic `pack` and hardened `unpack` (`zip 9.9.0` + `flate2` + `tar`).
5. `EnvPort` — read-only environment and XDG/runtime-dir lookup (never direct `std::env` in pure crates).
6. `GitPort` — bounded git metadata/worktree root checks (for project detection and non-worktree guardrails).
7. `DslEnginePort` — pure evaluation of a pre-loaded, `ReadRoot`-confined `ConfinedTsModuleGraph` into `DomainJsonValue` behind `&TrustToken<'_, DynamicDsl>`.

Consolidating former `formats`, `template`, `lint`, `emit`, and `app` inside `agent-gen-engine` eliminates `11` single-implementation pure pass-through traits (`TemplatePort`, `SpecDecodePort`, `SchemaExportPort`, `TreeParserPort`, `TomlTableEditorPort`, `JsonObjectMergerPort`, `MarkdownParserPort`, `ArtifactEmitter`, `ConfigMergeEmitter`, etc.) while preserving strict zero-I/O purity across all `5` engine submodules via per-crate `clippy.toml` and `xtask purity`.

---

### 2. Visibility-Hidden Crate Reuse, Complete Pinned `[workspace.dependencies]` BOM & Mechanical Anti-Leakage

**Core rule:** Crate hiding uses Rust visibility where it buys real security or isolation (`agent-gen-ports`, security wrappers, error opacity), and eliminates negative-ROI ceremony (`nutype`, `winnow`, `globset`, `pub(crate)` `bon` double-wrappers, bespoke rustdoc JSON walkers).

#### Private Backing Crates Inside `agent-gen-core`

| Domain Newtype / Facade | Private Backing Crate(s) / Impl | Encapsulated Invariant & Anti-Leakage Proof |
| --- | --- | --- |
| `SingleLineText<const MAX_CHARS: usize>`, `ByteCap<const MAX_BYTES: usize>`, `AgentSlug`, `KebabSlug`, `McpServerKey`, `EnvVarName`, `GitHubIdent` | First-party ~30-line declarative `macro_rules! validated_str_newtype!` over compact 16-byte `Box<str>` / `Box<[u8]>` (**drops `nutype`**) | Zero proc-macro compile tax, zero `unreachable_pub` warnings; `TryFrom<&str, Error = DomainError>`; `McpServerKey` stays purely syntactic (fleet policy sets live in `McpToolGroupsCatalog`); `GitHubIdent` accepts `[A-Za-z0-9._-]+` rejecting `.`/`..`/controls. |
| `Redacted<T: Redactable + ?Sized>` (`SecretText = Redacted<str>`, `SecretBytes = Redacted<[u8]>`) | `secrecy 0.10.3` `SecretBox<str>` / `SecretBox<[u8]>` + `zeroize 1.9.2` via `<T as private::SecretStorage>::Storage` | Zero `E0277`, zero `zeroize::Zeroize` in `cargo-public-api`; prints `<redacted>`; `with_exposed(&scope_proof, ...)` documented honestly as leak-hygiene (audited to allowlisted sink modules by `xtask purity` + `ast-grep`) with best-effort zeroization. |
| `SafeRelPath`, `DotSlashRelPath`, `HostPath` | `camino 1.2.6` `Utf8PathBuf` (pre-validated raw POSIX segments) | `SafeRelPath` never exposes `as_path()` or `Path::join`; rejects NUL, CR/LF, `..`, leading `/`, Windows drive syntax. |
| `LoopbackOrHttpsUrl` | `{ raw: Box<str>, parsed: url::Url }` (`url 2.5.9`) + ~25-line raw lexical/IPv4 guard | Preserves exact raw bytes (avoids WHATWG trailing-`/` rewrite); lexical guard rejects ASCII controls/whitespace, `\`, `@`, `#`, dot-segments, trailing dot, IPv4-mapped IPv6 (`[::ffff:127.0.0.1]`), and non-canonical numeric IPv4 (`0x7f000001`, `127.1`, `0177.0.0.1`) via `std::net::Ipv4Addr::from_str` before `url::Url::parse`. |
| `ApmSemVer` / `SpdxSkillLicense` | `semver 1.0.28` / `spdx 0.13.7` (MSRV `1.95` floor) | Private tuple fields; tested for exact parity against Python APM/skill classification. |
| `SkillName<Spec \| Portable \| Upload>` / `CollisionKey` | Unified **`icu_normalizer 2.4.0` + `icu_casemap 2.4.0`** (`default-features = false, features = ["compiled_data"]`; **drops `unicode-normalization`**) | Single Unicode data version across `NFKC` (`SkillName<Spec>`) and Unicode D145 canonical caseless `NFD(CaseMapper::new().fold_string(NFD(seg)))` (`CollisionKey`); never reads filesystem data providers. |
| `PathGlob` | ~30-line first-party Python `fnmatchcase` segment matcher (**drops `globset`**) | Exact `shims/glob.py` parity: `a/**` matches `"a"` and `"a/b"` (not `"ab"`), literal `{a,b}` preserved, `*` never crosses `/`, verified via `proptest`. |
| `Sha256Digest` / `FramedSha256` | `sha2 0.11.3` + `hex 0.4.3` + `subtle 2.6.1` | Validates lowercase hex before `hex::decode_to_slice`; manual `PartialEq`/`Eq` calls `bool::from(self.0[..].ct_eq(&other.0[..]))` privately (never exposes `subtle::ConstantTimeEq` publicly). |
| `IsoUtcTimestamp` | `jiff 0.2.37` (`default-features = false` — disables `tz-system`/`tzdb-*`) | Preserves validated raw string for wire parity; core never reads `TZ` or `/etc/localtime`. |
| `FrozenMap<K, V>` | `std::sync::Arc<std::collections::BTreeMap<K, V>>` | Cheap `Clone`, deterministic sorted order, zero `HashMap` nondeterminism. |
| `AgentBuilder`, `SkillBuilder` | Concise plain Rust fallible builders returning `Result<_, DomainError>` (**drops `pub(crate)` `bon` double-wrapper**) | Zero proc-macro tax, clear fallible validation, zero `bon::__::IsSet` leakage. |
| `DomainError`, `ParseError`, `CancelFlag` | `thiserror 2.0.21` (`#[derive(Debug, thiserror::Error)] #[error("{message}")]`); `CancelFlag(Arc<AtomicBool>)` | Zero `#[from]`, zero `#[source]`, zero field named `source`; `Error::source()` always returns `None`. |

#### Complete Pinned `[workspace.dependencies]` Table

Every direct workspace dependency is pinned before Task `0.2` and locked in committed `rust/agent-gen-rs/Cargo.lock` (verified compatible with `MSRV = 1.95`):

| Crate | Pinned Version | `default-features` & Features | Consumer Crate(s) | Observed MSRV |
| --- | --- | --- | --- | :---: |
| `camino` | `1.2.6` | default | `core`, `fs` | `1.61` |
| `hex` | `0.4.3` | default | `core` | `1.34` |
| `icu_casemap` | `2.4.0` | `default-features = false, features = ["compiled_data"]` | `core` | `1.88` |
| `icu_normalizer` | `2.4.0` | `default-features = false, features = ["compiled_data"]` | `core` | `1.88` |
| `jiff` | `0.2.37` | `default-features = false` | `core` | `1.70` |
| `secrecy` | `0.10.3` | default | `core` | `1.60` |
| `semver` | `1.0.28` | default | `core` | `1.68` |
| `sha2` | `0.11.3` | default | `core`, `fs`, `dsl` | `1.88` |
| `spdx` | `0.13.7` | default | `core` | **`1.95`** |
| `subtle` | `2.6.1` | default | `core` | `1.51` |
| `thiserror` | `2.0.21` | default | `core`, `engine`, `dsl`, `fs`, `cli` | `1.77` |
| `url` | `2.5.9` | default | `core` | `1.63` |
| `zeroize` | `1.9.2` | default | `core` | `1.85` |
| `base64` | `0.22.1` | default (`STANDARD`) | `engine` | `1.48` |
| `flate2` | `1.1.11` | default | `fs`, `engine` (`provider-schemas`) | `1.67` |
| `jsonschema` | `0.64.1` | `default-features = false, features = ["idna"]` | `engine` (`provider-schemas`), `testkit` | `1.85` |
| `minijinja` | `3.1.0` | `default-features = false, features = ["builtins", "fuel", "loop_controls", "multi_template", "std_collections", "adjacent_loop_items"]` | `engine` | `1.70` |
| `pulldown-cmark` | `0.13.6` | `default-features = false` | `engine` | `1.71.1` |
| `regex` | `1.13.2` | default (`RegexSet`) | `engine` | `1.65` |
| `schemars` | `1.2.3` | default | `engine` | `1.74` |
| `serde` | `1.0.229` | `default-features = false, features = ["std", "derive"]` | `engine`, `cli` | `1.56` |
| `serde_json` | `1.0.154` | `features = ["raw_value"]` | `engine`, `cli` | `1.71` |
| `serde_path_to_error` | `0.1.20` | default | `engine` | `1.61` |
| `serde-saphyr` | `2.2.0` | `default-features = false, features = ["deserialize", "serialize"]` (re-exports `granit_parser`) | `engine` | `1.89` |
| `similar` | `3.1.2` | default | `engine` | `1.85` |
| `toml_edit` | `0.22.27` | default (strict TOML 1.0 parity) | `engine` | `1.66` |
| `ts-rs` | `12.0.0` | `default-features = false, features = ["serde-compat"]` | `engine` | `1.78` |
| `oxc` | `0.137.0` | `default-features = false, features = ["ast_visit", "semantic", "transformer", "codegen"]` | `dsl` | `1.94` |
| `rquickjs` | `0.15.0` | `default-features = false, features = ["std", "loader"]` | `dsl` | `1.87` |
| `rustix` | `1.1.6` | `default-features = false, features = ["fs", "process", "std"]` | `fs` | `1.65` |
| `tar` | `0.4.46` | default | `fs` | `1.63` |
| `zip` | `9.9.0` | `default-features = false, features = ["deflate-flate2"]` | `fs` | `1.89` |
| `anstream` | `1.0.0` | default | `cli` | `1.66` |
| `annotate-snippets` | `0.12.18` | default | `cli` | `1.88` |
| `clap` | `4.6.10` | `features = ["derive"]` | `cli` | `1.85` |
| `clap_complete` | `4.6.12` | default (`unstable-dynamic` only under `dynamic-completions`) | `cli` | `1.85` |
| `clap_mangen` | `0.3.4` | default | `cli` | `1.85` |
| `signal-hook` | `0.3.18` | default | `cli` | `1.63` |
| `tracing` | `0.1.41` | default | `cli` | `1.63` |
| `tracing-subscriber` | `0.3.23` | `default-features = false, features = ["fmt", "env-filter", "ansi"]` | `cli` | `1.65` |
| `proptest` | `1.12.0` | default | `testkit` (dev) | `1.88` |
| `cargo_metadata` | `0.23.1` | default | `xtask` | `1.86` |
| `trybuild` | `1.0.126` | default | `tests/trybuild-compile-fail` (excluded) | `1.88` |

*Note: Spike 0A (`0.4`) may temporarily evaluate `boa_engine 0.22.0` (MSRV `1.91`) inside its spike harness only; production `agent-gen-dsl` locks one engine via the Spike 0A ADR.*

#### Mechanical Anti-Leakage, Feature Hygiene & Workspace Lints

| Gate | Enforcement Mechanism |
| --- | --- |
| I/O, env, net, process purity in `core`/`ports`/`engine` | Per-crate `clippy.toml` (`disallowed-types`/`disallowed-methods` banning `std::fs`, `std::env`, `std::net`, `std::process`, `std::time::SystemTime`, plus `minijinja::path_loader` and `minijinja::Environment::set_loader` in `agent-gen-engine/clippy.toml`; permitting test helpers via `allow-unwrap-in-tests = true`, `allow-expect-in-tests = true`, `allow-indexing-slicing-in-tests = true`; because Clippy `disallowed-types`/`disallowed-methods` has no `allow-disallowed-*-in-tests` flag, `agent-gen-engine/tests/{spike_parity,template,ts_schema}.rs` delegates test-only golden-file, Linux `RLIMIT_AS`, and `tsc` subprocess helpers to dev-dep `agent-gen-testkit` rather than calling `std::fs`/`std::process` directly; scoping `HashSet` exception strictly to `engine::template` `undeclared_variables` adapter which immediately converts to `BTreeSet`) + `cargo xtask purity` rejecting `#[allow(clippy::disallowed_*)]`, banning `with_verified_grant` outside `agent-gen-cli`, banning `Redacted::with_exposed` outside allowlisted sink modules, and asserting `[profile.release] panic = "unwind"`. |
| Exact `8`-member DAG & `trust-mint` isolation | `.cargo/config.toml` `[alias] xtask = "run --locked --package xtask --"`; `cargo xtask deps` enforces normal and dev workspace graphs separately, checks CLI-only `agent-gen-core/trust-mint`, and executes per-crate **`cargo check --locked -p <crate>`** across `{core, ports, engine, dsl, fs, testkit}` so `--workspace` feature unification never masks unauthorized minting; workspace-excluded `tests/trybuild-compile-fail` verifies negative compile-fail cases without `trust-mint`. |
| Zero foreign types/traits on boundary surfaces | `cargo xtask public-api` wraps `cargo-public-api` (`0.52.2`) scoped to **`agent-gen-ports`** (100% zero-3P) and **`agent-gen-core` security/error modules** (`Redacted`, `TrustToken`, `SecretOrRef`, `Sha256Digest`, `DomainError`), replacing brittle bespoke rustdoc JSON walkers. |
| Banned crates & Cargo feature footguns (`deny.toml`) | `[[bans.deny]]` + `[[bans.features]]` ban: `serde_yaml`, `serde_yml` (`RUSTSEC-2025-0068`), `pyo3`, `fs2`, `nutype`, `winnow`, `globset`, `bon`, `unicode-normalization`, `cap-std`, `interprocess`, `specta`, `basic-toml`, `rpds`, `im`, `tokio`, `axum`, `hyper`, `rustls`, `reqwest`, `tonic`, `opentelemetry-*`, `serde-saphyr/include`, `serde-saphyr/include_fs`, `serde_json/arbitrary_precision`, `serde_json/unbounded_depth`, `minijinja/debug`, `rquickjs/rust-alloc`, `rquickjs/allocator`, `rquickjs/bindgen`, `rquickjs/full`, `rquickjs/dyn-load`. |
| Determinism, panic safety & lints | Workspace lints: `unsafe_code = "forbid"` (all first-party crates; C-FFI risk of `rquickjs` audited in Spike 0A), `unreachable_pub = "deny"`, `clippy::unwrap_used`/`expect_used`/`panic`/`dbg_macro`/`indexing_slicing`/`print_stdout`/`print_stderr = "deny"` (with explicit test allowances in `clippy.toml`), `clippy::wildcard_enum_match_arm = "deny"` scoped to security/dispatch modules, `serde_json::Error::to_string` banned; **`[profile.release] panic = "unwind"`** pinned and verified by forced-panic release tests. |
| Compiler floor (`MSRV = 1.95`) & coverage gate | Committed `Cargo.lock`, `workspace.package.rust-version = "1.95"` inherited by all members, **NO hard `1.95` pin in `rust-toolchain.toml`** (so local `1.96.0` works cleanly), CI runs `cargo +1.95 check --locked` on both default features and `--no-default-features --features provider-schemas`; `cargo xtask verify-coverage` parses `cargo llvm-cov --json` and fails if region `< 85%`, branch `< 85%`, or `branches.count == 0`. |

---

### 3. Rust Domain Type System, Single-Source `const HarnessDescriptor` & Four Sound Security Proofs (`agent-gen-core`)

#### 3.1 Validated Newtypes, `DomainJsonValue` & Closed ADTs

- **Unit-typed scalars:** `SingleLineText<const MAX_CHARS: usize>(Box<str>)` counts Unicode scalar values (`chars().count()`, Pydantic `max_length` parity); `ByteCap<const MAX_BYTES: usize>(Box<[u8]>)` counts UTF-8 bytes (Antigravity `24,000`B rule cap, NTM configurable `64..=4,096`B persona part cap).
- **Lossless JSON AST:** `DomainJsonValue { Null, Bool(bool), Int(i64), Uint(u64), WideInt(Box<str>), Float(FiniteF64), Str(Box<str>), Array(Box<[DomainJsonValue]>), Object(FrozenMap<Box<str>, DomainJsonValue>) }`.
- **Closed ADTs:** `AccessPolicy` (`3`), `ToolCapability` (`17`), `RoleBody` (`4`: `Markdown | Structured | Template | File` — where `File` holds a `ReadRoot`-confined relative `SafeRelPath` + `template: bool`), `ConfigScope` (`Project | User | PluginStaged | CliJson | Admin` — `Project`, `PluginStaged`, and default `CliJson` enforce `EnvRefOnly`; `User` enforces `AllowUserLiteral`) vs `WritableScope` (`Admin` excluded), `HookEventRef` (`16` core + `16` Claude + `2` Copilot), `HookHandler<P>` (`4` standard `v2.1.0` variants: `Command | Prompt | Agent | Http`), `PluginManifestFormat` (`8`: `7` default + `GeminiExtension` via `ManifestFormatDescriptor`, `format_overrides`, and `extra_formats`), `RuleActivation` (`3`), `MarketplaceSource` (`3`: `Local | GitHub { owner: GitHubIdent, repo: GitHubIdent, ... } | HttpsUrl(LoopbackOrHttpsUrl)`), `SkillLicense` (`2`), and data-driven `McpToolGroupsCatalog` (moving `disabled_servers`, `project_only_servers`, server-group aliases, and workspace detection markers out of core primitives).
- **Single-source `const HarnessDescriptor` registry (`harness_table!`):**
  - Separates a zero-allocation borrowed `const HarnessDescriptor` (`&'static` slices, compile-time verified by `const _: () = assert_all_descriptors_consistent();`) from any owned runtime inspection view, eliminating `Arc<BTreeMap>`/`Box<str>` `const fn` compile errors.
  - Declares all `15` harnesses in exact order (`claude`, `codex`, `copilot`, `antigravity`, `antigravity_ide`, `kimi`, `gemini`, `opencode`, `grok`, `ntm`, `cao`, `cursor`, `windsurf`, `qwen`, `agent_skills`) and `5` aliases (`agy`, `agy-ide`, `antigravity-ide`, `grok-build`, `agent-skills`).
  - Owns **every** per-surface path and policy field in one place: `agent_rel_template`, `mcp_config` (`top_key`, `remote_url_key`, `transports`, `max_tools_cap`, `scope_paths`), `skill_dir_prefix`, `hook_rel_path`, `fail_policy` (`Claude`: `FailOpenUnlessExit2`; `Codex`/`Copilot`/`Antigravity`/`Grok`: `UnverifiedFailOpenRisk`; `Kimi`: `FailOpen`), `command_rel_template` (distinguishing staged `gemini/commands/<slug>.toml` from project-root `.gemini/commands/<slug>.toml`), `rule_rel_template`, `manifest_format`, and `leak_scan_paths` — removing `6` parallel drift-prone tables from `v2.1.0`.
  - Unifies **`11` first-class agent targets** (`AgentTargetId`/`AgentOverrides`, promoting `cursor` and `antigravity_ide` while keeping default target sets unchanged) and **`12` first-class standalone MCP targets** (`McpTargetId` across `McpBundleSpec`, `McpPolicySpec`, `McpPermissionsSpec`, and `mcp init`, keeping default `6` unchanged; `Cao` remains `InlineOnly`).

#### 3.2 Four Sound Compile-Time Security & Capability Proofs

```rust
mod private {
    pub trait Sealed {}
    pub trait SecretStorage: Sealed {
        type Storage;
        fn borrow_secret(storage: &Self::Storage) -> &Self;
    }
    pub trait CapabilityLatch: Sealed {
        fn latch() -> &'static core::sync::atomic::AtomicBool;
    }
    // `pub(super)` — never `pub` inside a private module (compiles cleanly under `#![deny(unreachable_pub)]`).
    pub(super) struct Seal(pub(super) ());
}

// Proof 1: Uninhabited Literal in Project/PluginStaged/default CliJson + scope-typed WriteTarget<P>
pub trait SecretPolicy: private::Sealed { type Literal; }
pub enum EnvRefOnly {}       impl private::Sealed for EnvRefOnly {}       impl SecretPolicy for EnvRefOnly       { type Literal = core::convert::Infallible; }
pub enum AllowUserLiteral {} impl private::Sealed for AllowUserLiteral {} impl SecretPolicy for AllowUserLiteral { type Literal = Redacted<str>; }
pub enum SecretOrRef<P: SecretPolicy> { EnvRef(EnvVarName), Literal(P::Literal) }
pub struct WriteTarget<P: SecretPolicy> { /* prevents User-policy configs from writing to Project targets */ }

// Proof 2: Redacted<str> / Redacted<[u8]> via private::SecretStorage + defined ScopeProof<'a>
pub trait Redactable: private::SecretStorage {}
pub trait NonSecret: private::Sealed {}
impl private::Sealed for () {}
impl NonSecret for () {}
impl private::Sealed for bool {}
impl NonSecret for bool {}
impl<R: NonSecret> private::Sealed for Result<R, DomainError> {}
impl<R: NonSecret> NonSecret for Result<R, DomainError> {} // Constrained — Result<String, DomainError> is rejected!

impl private::Sealed for str {}
impl private::SecretStorage for str {
    type Storage = secrecy::SecretBox<str>;
    fn borrow_secret(storage: &Self::Storage) -> &Self {
        secrecy::ExposeSecret::expose_secret(storage)
    }
}
impl Redactable for str {}

impl private::Sealed for [u8] {}
impl private::SecretStorage for [u8] {
    type Storage = secrecy::SecretBox<[u8]>;
    fn borrow_secret(storage: &Self::Storage) -> &Self {
        secrecy::ExposeSecret::expose_secret(storage)
    }
}
impl Redactable for [u8] {}

pub type SecretText = Redacted<str>;
pub type SecretBytes = Redacted<[u8]>;
pub struct Redacted<T: Redactable + ?Sized>(<T as private::SecretStorage>::Storage);
// Debug & Display print "<redacted>"; NO Clone, Serialize, Deserialize, PartialEq, Hash, Default.

/// Explicitly defined witness minted only from authorized user-scope emission contexts
/// (never constructible outside core/authorized sink entrypoints).
pub struct ScopeProof<'a> {
    _seal: private::Seal,
    _scope: core::marker::PhantomData<&'a AllowUserLiteral>,
}

impl<T: Redactable + ?Sized> Redacted<T> {
    /// Leak-hygiene guardrail (prevents accidental return-value cloning; NOT an unbypassable IFC sandbox
    /// against `&mut`/`RefCell` closure captures — call sites are restricted to allowlisted sink modules
    /// by `xtask purity` and `ast-grep`). Zeroization on drop is best-effort memory hygiene.
    pub fn with_exposed<R: NonSecret>(&self, _proof: &ScopeProof<'_>, f: impl FnOnce(&T) -> R) -> R {
        f(<T as private::SecretStorage>::borrow_secret(&self.0))
    }
}

// Proof 3: Capability discipline via CLI-only `trust-mint` + private latch + generative `'run` brand
pub trait Capability: private::CapabilityLatch {}
pub enum BundledHooks {}    // impl private::Sealed + private::CapabilityLatch + Capability
pub enum ProjectStdioMcp {} // impl private::Sealed + private::CapabilityLatch + Capability
pub enum DynamicDsl {}      // impl private::Sealed + private::CapabilityLatch + Capability

pub struct TrustToken<'run, C: Capability> {
    _seal: private::Seal,
    _nonce: core::num::NonZeroU64,
    _brand: core::marker::PhantomData<fn(&'run ()) -> (&'run (), C)>, // invariant generative brand
}

#[cfg(feature = "trust-mint")]
pub fn with_verified_grant<C: Capability, R>(
    grant: VerifiedGrant<C>,
    f: impl for<'run> FnOnce(TrustToken<'run, C>) -> R,
) -> R { /* validates private per-capability latch / SHA-256 constant-time pin and yields branded token */ }

// Proof 4: Split ReadRoot vs WriteRoot: ReadRoot (check/validate/inspect/lint-ro physically cannot write)
pub trait ReadRoot {
    fn id(&self) -> &PinnedRootId;
    fn list_regular_files(&self) -> Result<WalkReport, DomainError>;
    fn read_snapshot(&self, path: &SafeRelPath) -> Result<FileSnapshot, DomainError>;
}
pub trait WriteRoot: ReadRoot {
    fn verify_batch_preconditions(&self, entries: &[WriteEntry<'_>]) -> Result<(), DomainError>;
    fn write_atomic_cas(&self, entry: WriteEntry<'_>) -> Result<WriteOutcome, DomainError>;
    fn remove_orphan_cas(&self, target: &OrphanRemoval) -> Result<(), DomainError>;
}
```

#### 3.3 Three-Lane Error & Exit-Code Algebra

- **Lane 1:** `Result<T, DomainError>` and `BatchResult<T, E>`.
- **Lane 2:** `#[repr(u8)] pub enum ExitCode { Ok = 0, Validation = 2, Policy = 3, PathSafety = 4, IoConfig = 5, TrustDenied = 6, Drift = 10, Internal = 70, Interrupted = 130 }` and `FailureExitCode` (excluding `Ok`). `DomainError { exit: FailureExitCode, reason: ReasonCode, message: &'static str, details: FrozenMap<Box<str>, DomainJsonValue> }` preserves all `27` `v2.1.0` `ReasonCode` wire strings plus `DslUnsupported` (`"dsl_unsupported"`). Every parse/template/DSL/validation error populates safe non-secret structural coordinates in `details` (`file`, `line`, `column`, `field_path`, `undeclared_vars`). Archive failures split explicitly into `2/validation_failed` (corrupt/truncated archive, CRC failure) vs `3/policy_violation` (bomb bounds, encryption, disallowed PAX, forbidden files/dirs). Command-level JSON error envelopes preserve Python's **6-key schema** (`ok`, `exit_code`, `reason_code`, `error`, `details` object, `command`). `Error::source()` always returns `None`.
- **Lane 3:** `FatalInvariant` (not `std::error::Error`, no `From` into `DomainError`) handled exclusively in `agent-gen-cli` (`ExitCode::Internal = 70`).

---

### 4. Flexible, Strictly Additive Rust CLI Facade (`agent-gen-cli`) & 6-Domain Enhancements

All `v2.1.0` commands (`6` top-level verbs + `19` subcommands), default target sets, and JSON wire schemas remain backward-compatible via hidden aliases and defaults, while adding unified flexibility across all `6` lifecycle domains:

| Lifecycle Domain | Strictly Additive `v3.0.0` CLI & Architecture Capability |
| --- | --- |
| **1. Config** | Unifies `12` standalone MCP providers across `McpBundleSpec`/`McpPolicySpec`/`McpPermissionsSpec`/`mcp init` (default `6` preserved); backs ~10 JSON MCP providers with one `DataDrivenJsonMcpEmitter` driven by `const HarnessDescriptor`; moves fleet server sets (`disabled_servers`, `project_only_servers`, server-group aliases, project markers) into `McpToolGroupsCatalog` (`--tool-groups` / `MCP_TOOL_GROUPS_PATH`); supports optional project/user tool config (never trust pins); adds `--format`/`-f` to `mcp schema`; uses `clap 4.6.10` derive (`#[command(flatten)]`, `global = true` trust/format groups + canonical v3 flags with hidden v2 aliases). |
| **2. Skills** | Adds `agent-gen skills unpack <archive> -o <dir> [--validate-profile <spec\|portable\|upload\|artagon>]`; adds `agent-gen skills apm {compile,check,validate}` (`apm.yml`, `apm.lock.yaml`, `apm.exports.json`); adds `--profile`, repeatable `--exclude <PathGlob>` (default excluding `evals/**` on `--profile upload`), and `--prefix <SafeRelPath>` to `skills pack`; allows `skills validate` to accept multiple paths, `--recursive`, archives, or `skill-gen/v1` specs; emits portable `skills/<name>/agents/openai.yaml` under `HarnessId::AgentSkills` when `sidecar` is present. |
| **3. Plugins** | Extends `PluginBundle` (and composable workspace manifest) to unify `agents`, `skills`, `manifest`, `commands`, `rules`, `hooks`, `mcp`, and `apm` so `packages/artagon-agent-gen/tests/fixtures/upstream/qmd_plugin` compiles and checks end-to-end; adds `format_overrides: FrozenMap<PluginManifestFormat, ManifestOverride>` backed by `ManifestFormatDescriptor` and `extra_formats` (retaining `emit_gemini_extension` as deprecated alias); exposes standalone `command-gen/v1` and `rule-gen/v1`; widens GitHub marketplace owner/repo to `GitHubIdent` (`[A-Za-z0-9._-]+`) and adds `HttpsUrl` marketplace source. |
| **4. Generation** | Routes all `5` CLI domains (`compile`/`check`/`validate`/`inspect`, `mcp`, `skills`, `hooks`, `plugins`) through one shared `SpecRef` (`<path>` or `<path>.ts[:<entrypoint>]`) + `--allow-ts-dsl` unlocking all `6` `define*` helpers + `extendAgent`/`withOverrides`; promotes `cursor`/`antigravity_ide` into `11` first-class `AgentTargetId`/`AgentOverrides` (preserving defaults); adds `kind: "file"` `RoleBody` + bounded in-memory template partials; populates non-secret structural error spans in `DomainError.details`. |
| **5. Updates & Standard Hooks** | Preserves standard `project_hooks` + `6` standard hook targets matching exact `v2.1.0` `fail_closed` (`claude`-only `fail_closed: true`; `codex`/`copilot`/`antigravity`/`grok`/`kimi` -> `3/fail_closed_unsupported`); adds user-scope-only `--hook-allowlist <HostPath>` + repeatable `--trust-hook-sha256 <bundle>=<64-hex>` + `agent-gen hooks pin <spec...>` (`--write`, `--format text\|json`; default store `$XDG_CONFIG_HOME/agent-gen/trust.toml`, `0o600`, rejecting project-scope pin files with exit `6`); adds uniform `--dry-run` (exit `0`), `--diff`, `--stat` on all `compile` verbs + `--stat`/`--no-diff` on `check`; adds opt-in `--prune` + excluded-server removal / confined state ledger for `ORPHAN` cleanup; runs two-phase CAS batch pre-verification under lock; adds `validate --migration-audit <dir>` (inventorying `.py` specs and YAML 1.1 plain scalars). |
| **6. Linting** | Adds unified `agent-gen lint <path...>` (auto-detecting skills, plugins, Markdown trees, specs) with stable rule IDs, `--select`/`--ignore`/`--deny`/`--warn`/`--allow` (`--strict-links` alias covering skills, agents, rules, commands, and plugins), `--fail-on <error\|warning>`, `--format <text\|json\|sarif>`, safe mechanical `--fix` via `WriteRoot` CAS, default-on embedded `31/31` `provider-schemas` (`lint --provider-schemas` / `validate --provider-schemas`), and frontmatter-resilient raw-source security scans even when `SKILL.md` frontmatter fails `AmbiguousScalar`. |

#### CLI Plumbing, Output Hygiene & Cutover Launcher

- **`clap 4.6.10` Derive + `DomainParser<T>`:** `impl<T: Clone + Send + Sync + 'static> TypedValueParser for DomainParser<T>` validates domain arguments into `CliInvocation` (never storing `Redacted` in `ArgMatches`). A **raw-argv pre-scan stopping at `--`** detects `--format json` / `--format=json` / `-f json` / `-fjson` so `clap` parse failures emit the exact 6-key JSON error envelope. Off-hot-path completions use stable `clap_complete` (`unstable-dynamic` gated behind non-default `dynamic-completions`) and `clap_mangen`.
- **Cold-Start Fast Paths:** `--version` (`agent-gen 3.0.0`) and `--help` return before constructing adapters or `tracing` (`< 20 ms` median across 50 fresh runs each).
- **Dual-Channel Output, `TerminalSafe` & UTF-16 Surrogate-Safe JSON:**
  - `stdout` (`--format json`): Custom `serde_json::ser::Formatter` (shared with JSON artifact printing) escapes DEL, C1 (`U+0080..=U+009F`), bidi controls/marks (`U+200E/200F`, `U+061C`, `U+202A..=U+202E`, `U+2066..=U+2069`), zero-width (`U+200B..=U+200D`, `U+FEFF`), BMP variation selectors (`U+FE00..=U+FE0F`), and `U+2028`/`U+2029` as `\uXXXX`, and escapes **astral scalars `> U+FFFF`** (Unicode Tags `U+E0000..=U+E007F`, Supplementary Variation Selectors `U+E0100..=U+E01EF`) strictly as **RFC 8259 §7 UTF-16 surrogate pairs** (`\uHHHH\uLLLL` via `char::encode_utf16`, never invalid 5-hex `\uXXXXX`), verified by `serde_json::from_str` round-trip. Forbids raw JSON fragments on `stdout` except validated `^-?[0-9]+$` `WideInt`; LF-terminated.
  - `stdout` (`--format text`): ALL human text output (`targets`, `inspect`, `compile`, `check`, `lint`, `mcp sync --dry-run`, `mcp print-permissions`, `hooks pin`) routes through **`TerminalSafe` + `anstream 1.0.0`** honoring `NO_COLOR > FORCE_COLOR`.
  - `stderr`: `TerminalSafe` + `anstream 1.0.0` + `annotate-snippets 0.12.18` (redacted non-secret spans only) + `tracing-subscriber` (`#[instrument(skip_all)]`), honoring **`NO_COLOR > FORCE_COLOR`**.
  - `TerminalSafe`: Sole text writer input type, escaping `\`, C0 (except LF/TAB), DEL, C1, OSC-52/ESC, bidi controls/marks, zero-width, Unicode Tags, variation selectors, and `U+2028`/`U+2029`.
- **Top-Level Panic & Signal Latch:** `[profile.release] panic = "unwind"` + `std::panic::catch_unwind` + static panic hook emit sanitized `ExitCode::Internal (70)` with zero backtrace or secret canary; `signal-hook 0.3` sets `CancelFlag` on `SIGINT`, cleans staged temps, preserves committed receipts, and exits `130`.
- **Exact `scripts/agent-gen.py` Cutover Contract (Phase 7):** Python `3.9`-parseable launcher resolving the Rust binary strictly in order: (1) `AGENT_GEN_BIN` env var, (2) repo-relative `rust/agent-gen-rs/target/release/agent-gen`, verifying `--version == "agent-gen 3.0.0"` before delegation (never unverified `PATH` lookup that could silently invoke `.venv/bin/agent-gen` Python `v2.1.0`). Emits the exact **6-key JSON error envelope** (`+ "details": {}`) when `--format json` / `-fjson` precedes `--` and the binary is missing/mismatched (exit `2` with actionable build remediation). Calls `os.execv` **only** on POSIX under `if __name__ == "__main__"` (preserving `subprocess.run` for programmatic `main(argv)` calls and non-POSIX test harnesses), alongside documenting Python `pyproject.toml` console-script retirement.

---

### 5. Pure Zero-I/O Engine Submodules (`agent-gen-engine`) & POSIX Confined FS/Archive Adapter (`agent-gen-fs`)

| Subsystem | Module / Crate | Pinned Backing Crates | Hardened Invariants |
| --- | --- | --- | --- |
| **Strict YAML** | `engine::formats::yaml` | `serde-saphyr 2.2.0` (`default-features = false, features = ["deserialize", "serialize"]`, re-exporting `serde_saphyr::granit_parser`; **no separate `granit` pin**) | Preflight iterates `for item in serde_saphyr::granit_parser::Parser::new_from_str(input)` checking anchors/aliases/tags/merge/non-string keys and rejecting D5 `AmbiguousScalar` strictly on **`ScalarStyle::Plain`** (`yes`/`no`/`on`/`off`/`y`/`n` booleans, `~` null, sexagesimal, legacy `0777` octal, numeric underscores, bare ISO dates/timestamps, merge `<<`, exit `2/schema_parse_error` + non-secret key/span hint). Parses via `serde_saphyr::options!` + `serde_saphyr::budget!` (`max_aliases: 0`, `max_anchors: 0`, `max_documents: 1`, `max_depth: 64`, `strict_booleans: true`, `merge_keys: MergeKeyPolicy::Error`, `reject_unsupported_tags: true`, `allow_numeric_underscores: false`, `non_finite_float_policy: NonFiniteFloatPolicy::Reject`, `duplicate_keys: DuplicateKeyPolicy::Error`, `with_snippet: false`; bans `serde-saphyr/include` & `include_fs` and `serde_yaml`/`serde_yml`; YAML alias removal documented in migration guide). Spike 0B benchmarks `serde-saphyr` serializer (`ser_options!`) before any small custom YAML fallback printer. |
| **Format-Preserving TOML** | `engine::formats::toml` | Exact **`toml_edit 0.22.27`** (`DocumentMut`) + pinned Python `tomllib` / TOML 1.0 conformance oracle | Strict TOML 1.0 parity for Codex & Grok `OwnedTomlTables` MCP merges, staged `gemini/commands/<slug>.toml` (distinct from project-root `.gemini/commands/<slug>.toml`), and NTM TOML emission; rejects marker smuggling, split/dotted managed tables, and CR; rescues comments; verifies BOTH NaN-safe unmanaged-subtree equality (`f64::to_bits()`) AND byte-identical untouched ranges across two idempotent syncs. |
| **Strict JSON** | `engine::formats::json` | `serde_json 1.0.154` (**`features = ["raw_value"]`**; bans `arbitrary_precision`, `unbounded_depth`) + `serde_path_to_error 0.1.20` | Recursive `UniqueKey` visitor tracks explicit cumulative **`depth <= 64`** across `&RawValue` subtrees, rejects duplicate keys **post-unescape** (`{"a":1,"\u0061":2}` -> `2/schema_parse_error`), classifies `.`/`e`/`E` as finite floats else `i64` -> `u64` -> lossless **`WideInt(Box<str>)`** (`^-?[0-9]+$`), calls `Deserializer::end()`, refuses `.jsonc` (incl. OpenCode sibling-only `5/jsonc_merge_unsupported`), never calls `serde_json::Error::to_string()`, and shares the custom UTF-16 surrogate-safe `Formatter` for JSON artifact emission and stdout. |
| **Frontmatter & Wire DTOs** | `engine::formats::dto` | 12-line zero-dep LF `---` splitter (**drops `winnow`**) + private `serde` Wire DTOs | Strict LF-only splitter matching `shims/parsing.py:62-74`; private DTOs (`deny_unknown_fields`, internal struct-variant tags `kind`/`transport`, zero `flatten`/`untagged`); hand-written strict DTOs for security/union roots (`SecretOrRef`, `RoleBody`, `HookHandler`, `McpServerSpec`, `ApmManifest`) + declarative **`define_wire_pair!`** macro for simple field-mirroring structs. |
| **Offline JSON Schema** | `engine::formats::schema` & `testkit` | `schemars 1.2.3` + **`jsonschema 0.64.1`** (`default-features = false, features = ["idna"]`, zero HTTP/file egress) | `jsonschema::draft202012::options().with_retriever(Allowlisted).should_validate_formats(true)` verifying all `31/31` verbatim vendored Draft 2020-12 schemas (`26` roots + `5` Antigravity helpers, SHA-256 `PROVENANCE.json`, negative tamper/missing-helper tests); embedded compressed behind default-on `provider-schemas` feature for runtime `lint`/`validate --provider-schemas` and shared in `agent-gen-testkit`. |
| **Sandboxed Templates** | `engine::template` | **`minijinja 3.1.0`** (`default-features = false, features = ["builtins", "fuel", "loop_controls", "multi_template", "std_collections", "adjacent_loop_items"]`; `serde`/`debug` off; `minijinja/debug` banned in `deny.toml`; `minijinja::path_loader` & `Environment::set_loader` banned in `agent-gen-engine/clippy.toml`) | Converts `TemplateContext` via `Into<Value>`; configures Jinja2 whitespace via **`SyntaxConfig::builder()`** (`trim_blocks`, `lstrip_blocks`, `keep_trailing_newline`), `UndefinedBehavior::Strict`, **explicitly calls `env.remove_global("debug")`** (since `debug()` lives under `builtins`), runs `undeclared_variables(true)` preflight (converted to `BTreeSet`, reporting safe names in `details.undeclared_vars`), sets calibrated **`MAX_FUEL = 100_000`** (~6.4 MiB worst-case) + `set_recursion_limit(64)` + `state.consume_fuel(...)` in `mcp_tool`/`skill_ref` + lightweight `CappedWriter` (`MAX_OUTPUT_BYTES = 1_048_576`), resolves `{% include %}` strictly against pre-registered `add_template_owned(...)` in-memory partials loaded once via `ReadRoot`, and is verified under a **Linux-only `RLIMIT_AS = 128 MiB` subprocess test** (hosted via `agent-gen-testkit` helper) exiting `2/template_render_error`. |
| **Markdown AST & Security Linter** | `engine::lint` | `pulldown-cmark 0.13.6` (`Parser::new_with_broken_link_callback(...).into_offset_iter()`) + **`regex 1.13.2` `RegexSet`** | Suppresses inline/fenced/indented code pseudo-links by default; captures unresolved references (`BrokenLink.span`); builds `DocIndex`/`LinkGraph` with 1-based line + Unicode-scalar column `Span`s, ~30-line first-party GFM `#heading` slugger, `SafeRelPath` containment, and 1-hop depth; compiles the 8 credential patterns into one linear-time `RegexSet` replacing `_scanner_tables.py:32`'s `(?!ant-)` lookahead with `\bsk-(?:proj-\|live-\|test-)?[A-Za-z0-9_-]{20,}` + `!matched.starts_with("sk-ant-")`; powers `agent-gen lint` (rule IDs, SARIF, safe `--fix`) while continuing raw-source Glassworm/secret/forbidden-path/link scans even when `SKILL.md` frontmatter fails `AmbiguousScalar`. |
| **Pure Emitters & Orchestration** | `engine::emit`, `engine::app` | `similar 3.1.2`, `base64 0.22.1`, `serde_json`, `toml_edit`, `serde-saphyr` | Unified `11` agents, `12` standalone MCP (`DataDrivenJsonMcpEmitter` + Codex/Grok `toml_edit`), `6` standard hook targets (`v2.1.0` `fail_closed`: Claude-only `fail_closed: true`; others `3/fail_closed_unsupported`), skills/sidecars (including portable `skills/<name>/agents/openai.yaml`)/APM, commands, rules, `7+1` plugin manifests (`format_overrides`, `extra_formats`), marketplaces, unified redacted diffs (`similar`), `bytes_b64` (`base64`), two-phase CAS preflight, opt-in `--prune` / excluded-server removal, and `CancelFlag` receipts. |
| **POSIX-Only Confined `dir_fd` FS** | `agent-gen-fs` | Direct POSIX **`rustix 1.1.6`** (`fs`, `process`, `std`; `compile_error!` on non-Unix; **drops `cap-std`**) | Runs **`check_root_ancestors`** via `lstat` on uncanonicalized root components allowing ONLY Darwin depth-1 `/tmp`, `/var`, `/etc` -> `/private/*` and rejecting all other root/ancestor symlinks (`4/symlink_rejected`), then opens pinned `root_fd` (`O_DIRECTORY\|O_NOFOLLOW\|O_CLOEXEC`) and pins `(st_dev, st_ino)`. Enforces `O_DIRECTORY\|O_NOFOLLOW\|O_CLOEXEC` and **descendant `st_dev == root_dev`** mount-boundary checks on every read/write/walk; `O_NONBLOCK` FIFO + `S_ISREG` + `st_nlink == 1` + 16 MiB cap; depth-64 iterative walk (`WalkEntry::Skipped`); `0o600` clamp; D145 `NFD(casefold(NFD))` collisions; **off-worktree never-unlink `File::try_lock()` lockfiles** in verified per-UID `0o700` runtime dirs (`$XDG_RUNTIME_DIR/ag/locks/<dev>-<ino>.lock` / `$TMPDIR/ag/locks/<dev>-<ino>.lock`) with post-lock `fstat(lock_fd).ino == statat(lock_dir_fd, name).ino` verification; explicit two-branch atomic writes under lock: (a) **absent target** -> `renameat_with(..., RenameFlags::NOREPLACE)` mapping `EEXIST` -> `5/cas_conflict` and `ENOSYS`/`EINVAL`/`EOPNOTSUPP` -> fail-closed `5/io_config_error`, (b) **existing target** -> re-verify `fstatat(AT_SYMLINK_NOFOLLOW)` non-symlink regular file matching `(st_dev, st_ino, sha256)`, then `renameat` + `fsync(parent_fd)`. |
| **Deterministic Archives** | `agent-gen-fs` | **`zip 9.9.0`** (`default-features = false, features = ["deflate-flate2"]`) + `flate2 1.1.11` (`MultiGzDecoder`) + `tar 0.4.46` | Calls `ZipArchive::validate_header_consistency()` / `enforce_header_consistency(true)` (replacing hand-rolled binary LFH parsing), allows `Stored`/`Deflated` only, rejects encrypted entries (`flag_bits & 0x1`), checks `name_raw()`, and requires bounded full-EOF reads for CRC-32 validation. Wraps gzip/TAR streams in **upstream cumulative compressed + total decoded byte caps** (covering PAX/GNU metadata, headers, padding, and `MultiGzDecoder` EOF drain past TAR zero blocks separately from the `30 MiB` file-payload cap). Classifies PAX keys (accept `path`/`size`/`mtime`, ignore harmless macOS `bsdtar` `SCHILY.xattr.*`/`LIBARCHIVE.xattr.*`/`atime`/`ctime`, reject `GNU.sparse.*`/overrides) and admits only `Regular`/`Directory` entries (no symlinks, hardlinks, global `g`, sparse `S`, devices, FIFOs; never `unpack_in`). Preserves all `v2.1.0` forbidden filenames (`hooks.json`, `settings.json`, `settings.local.json`, `config.toml`, `.mcp.json`, `mcp.json`, `mcp_config.json`), forbidden dirs (`hooks/`, `bin/`), `0o755` `scripts/`-only clamp, `10,000`-entry / `30 MiB` caps, D145 collisions, `2`-vs-`3` exit split, and post-rejection clean-tree checks. |

---

### 6. TypeScript-First In-Process DSL (`agent-gen-dsl`, Default-On Feature `ts-dsl`)

```rust
pub trait DslEnginePort {
    fn eval_spec(
        &self,
        graph: &ConfinedTsModuleGraph, // Loaded via ReadRoot (O_NOFOLLOW, st_mode & 0o022 == 0, st_uid == euid||0, <= 1 MiB total, <= 32 files, cycle-checked, SHA-256)
        entrypoint: Option<&str>,
        trust: &TrustToken<'_, DynamicDsl>,
    ) -> Result<DomainJsonValue, DomainError>;
}
```

1. **Trust, Cross-Domain `SpecRef` & Confined Load:** Shared `SpecRef` (`<path>` or `<path>.ts[:<entrypoint>]`) wires `.ts` execution across **all `5` CLI domains** (`compile`/`check`/`validate`/`inspect`, `mcp`, `skills`, `hooks`, `plugins`). Requires `&TrustToken<'_, DynamicDsl>` minted strictly from `--allow-ts-dsl` (`6/dsl_trust_required` before opening any `.ts` file otherwise; legacy `.py[:fn]` exits `6/dsl_unsupported` uniformly across all `5` domains with zero `pyo3` and zero sibling fallback). Logs `TerminalSafe` path + SHA-256 digest to `stderr`.
2. **Stage 1 — `oxc 0.137` AST Validation, Import Rewrite & Confined Relative Bundling:**
   - Pinned `oxc 0.137.0` (`ast_visit`, `semantic`, `transformer`, `codegen`, `MSRV 1.94`, compatible with `1.95`/`1.96.0`; rejects `0.154` `MSRV 1.97`).
   - After `SemanticBuilder::new().build(&program)`, an explicit AST pre-pass allows ONLY:
     - `import type` / `export type` (erased by `Transformer`),
     - static named value imports strictly from exact specifier `"artagon-agent-gen"` referencing only the shared allowlisted helpers (`defineAgent`, `defineBundle`, `defineMcpBundle`, `defineHookBundle`, `defineSkillBundle`, `definePluginBundle`, `extendAgent`, `withOverrides`; rejecting default/namespace/side-effect imports), **rewritten into local `const` bindings** sourced from a non-writable frozen prelude object,
     - `ReadRoot`-confined relative `./` (and `../` staying inside `ReadRoot`) `.ts` imports loaded under identical confinement (`O_NOFOLLOW`, `st_mode & 0o022 == 0`, `st_uid == euid || 0`, `<= 1 MiB` aggregate, `<= 32` files, cycle-rejected, zero `node_modules`/network/root-escape) and bundled in-memory before VM execution,
     - static `export default` or named `export` declarations.
   - Rejects ALL `ImportExpression` (`import(...)`) AST nodes and all non-allowlisted bare/URL specifiers with `2/validation_failed` before `Transformer::build_with_scoping` -> `Codegen`.
3. **Stage 2 — Hermetic JS VM (`rquickjs 0.15` Minimal `loader`), Microtask Drain & Active-Guard Extraction:**
   - Pins **`rquickjs 0.15.0`** with minimal **`default-features = false, features = ["std", "loader"]`** (explicitly banning `rust-alloc`, `allocator`, `bindgen`, `full`, and `dyn-load` in `deny.toml` so `set_memory_limit(32 MiB)` is never silently disabled and `libclang` is never required). Installs a strictly **null/fail-closed module loader** rejecting every `resolve`/`load` call (defeating `Function("return import('fs')")()` and indirect `eval`), exposes zero FS/net/env/process/timer/`require` globals, freezes JS intrinsics (`Object.freeze(Object.prototype)`, etc.), and injects the frozen prelude helpers generated from **one shared table** with `agent-gen.d.ts`.
   - Enforces `set_memory_limit(32 MiB)`, `set_max_stack_size(256 KiB)`, and `set_interrupt_handler` (`2,000 ms` engine timeout; `2,200 ms` watchdog ceiling in Spike 0A; subprocess `RLIMIT_AS`/`RLIMIT_CPU` watchdog fallback if any native builtin evades interrupts). **Drains all pending microtask jobs inside the active guard**, mapping any unhandled rejection to `2/validation_failed`.
   - **Exact active-guard extraction order per value:**
     1. enforce visited-node (`<= 65,536`) and depth (`<= 64`) caps,
     2. inspect raw engine internal type tags **before** any MOP operation (`Value::is_proxy`, `is_function`, `is_promise`, `is_symbol`, `is_big_int`, exotic builtins `Date`/`RegExp`/`Map`/`Set`/`TypedArray`/`ArrayBuffer`/`Error`/boxed primitives -> reject immediately before `get_prototype`/`own_keys`),
     3. verify prototype (`Object.prototype` or `null` for plain objects; `Array.prototype` for arrays),
     4. for arrays, fetch `own_keys` first and verify `length <= 65,536` and **`own_keys.len() == length + 1`** (defeating sparse-array `length = 4294967295` CPU bombs and extra non-index properties in `O(own_keys)` time),
     5. inspect own-data descriptors rejecting `Symbol` keys, non-enumerable keys (other than array `"length"`), own `"__proto__"` keys, and accessor descriptors (`get`/`set`),
     6. enforce strict coercion: reject `NaN`/`±Inf`/`BigInt`/`Symbol`/lone UTF-16 surrogates and integral `f64` outside `±9_007_199_254_740_991` (`±2^53 - 1`); normalize `-0.0 -> 0`; map safe integral `f64` -> `Int`/`Uint` else `Float`; omit object keys with own value `undefined`; reject `undefined` array elements.
   - **Safe exception handling:** Never call JS `toString()`/`valueOf()`/`Symbol.toPrimitive` or getters when inspecting thrown errors; map non-budget exceptions to redacted `2/validation_failed` (with safe VM file/line/col spans where available) and budget exhaustion to `3/policy_violation`.
4. **Stage 3 — Composition, `agent-gen schema --ts` & Spike 0A No-Go Profile:** `agent-gen-engine::app` passes `DomainJsonValue` directly to `engine::formats::decode_domain_json` to construct validated `agent-gen-core` ADTs. `agent-gen schema --ts` emits deterministic single-file `agent-gen.d.ts` via **`ts-rs 12.0.0`** (`default-features = false, features = ["serde-compat"]`, no `format`, assembled deterministically via `TS::decl()`, dropping RC-locked `specta`) plus the shared helper declarations (`-o` writes via `WriteRoot` with empty `stdout`). Under a Spike 0A No-Go, `agent-gen-cli` compiles cleanly with `--no-default-features --features provider-schemas` (dropping `agent-gen-dsl` and returning `6/dsl_unsupported` on `.ts` specs without blocking P0 `v3.0.0`).

---

## Decisions

### Locked Architectural Decisions (D1–D7, Updated Post-Round 2)

| ID | Decision Axis | Locked Choice | Rationale |
| --- | --- | --- | --- |
| **D1** | Workspace Layout & Platform | `rust/agent-gen-rs/`; cohesive **`8`-member / `7`-port** workspace (`core`, `ports`, `engine`, optional default-on `dsl`, POSIX-only `fs`, `cli`, dev `testkit`, `xtask`) + workspace-excluded `tests/trybuild-compile-fail` & `fuzz`; `resolver = "3"`, `workspace.package.rust-version = "1.95"` (no hard `1.95` pin in `rust-toolchain.toml`), `[profile.release] panic = "unwind"`, POSIX-only (Linux `ext4`, macOS `APFS`) | Cuts cross-crate and trait-object ceremony ~50% while preserving 100% of zero-I/O purity and compile-time security proofs; eliminates `--workspace` `trust-mint` leakage and untested Windows `cap-std` scope. |
| **D2** | Core Purity & Crate Reuse | Standard `std` `agent-gen-core` + local `macro_rules!` over `Box<str>` (drops `nutype`, `winnow`, `globset`, `pub(crate)` `bon`) + unified `icu_normalizer`/`icu_casemap` `2.4.0` (`compiled_data`) + `similar 3.1.2` + `base64 0.22.1` + `cargo-public-api` scoped to `ports` + `core` security/error modules | Maximizes audited crate reuse with verified zero foreign leaks on boundary surfaces and zero negative-ROI double-wrapping. |
| **D3** | Boundary Decoding, Serialization & Schemas | Private Wire DTOs (`define_wire_pair!` for simple structs; hand-written strict DTOs for security/union roots) + `serde_json` UTF-16 surrogate-safe `Formatter` + `toml_edit 0.22.27` `DocumentMut` + Spike 0B-benchmarked `serde-saphyr` serializer + default-on embedded `31/31` `jsonschema 0.64.1` (`idna`) `provider-schemas` | Eliminates reinvented JSON/TOML printers, cuts DTO duplication, enforces strict TOML 1.0 parity, and brings offline `31/31` schema validation to production CLI users. |
| **D4** | Programmable DSL (`agent-gen-dsl`) | Default-on `ts-dsl` Cargo feature wired across all `5` CLI domains (`SpecRef`, all `6` `define*` + `extendAgent`/`withOverrides`), `oxc 0.137` AST import rewrite + confined `ReadRoot` `./` imports, `rquickjs 0.15` minimal `loader` + null loader + microtask drain + `is_proxy`/sparse-array extraction, `ts-rs 12` `.d.ts`; `.py` exits `6/dsl_unsupported` | Zero Node.js/venv/`pyo3`; unlocks all advertised helpers; keeps Spike 0A No-Go cleanly decoupled from P0 `v3.0.0`. |
| **D5** | Strict YAML 1.2 & Plain Scalars | `serde-saphyr 2.2.0` (`options!`/`budget!`, `max_aliases: 0`, `max_anchors: 0`, strict policies, `include`/`include_fs` banned) + re-exported `serde_saphyr::granit_parser::Parser` `Iterator` `ScalarStyle::Plain` preflight enumerating exact YAML 1.1 rejected classes + frontmatter-resilient scans in `skills validate`/`lint` | Fixes broken `granit` pin and `#[non_exhaustive]` compile error; guarantees PyYAML/YAML-1.2 equivalence without blinding security scans on third-party skills. |
| **D6** | Flexible Additive Rust CLI | Unified `11` agents / `12` MCP on `const HarnessDescriptor` + `DataDrivenJsonMcpEmitter` + `McpToolGroupsCatalog`; `agent-gen lint` (rule IDs, SARIF, `--fix`, `--provider-schemas`); `skills unpack`/`apm`/`pack` exclusions; extended `PluginBundle`; user-scope `--hook-allowlist` + `hooks pin`; `--dry-run`/`--diff`/`--prune` + two-phase CAS + `validate --migration-audit` | Delivers a flexible, cohesive Rust CLI across all `6` lifecycle domains while keeping 100% `v2.1.0` compatibility. |
| **D7** | **Deferred Scope: Persistent Hook Daemon (`rust-agent-gen-hook-server`)** | **Deferred out of `v3.0.0` to follow-up OpenSpec change `rust-agent-gen-hook-server`** (standard `project_hooks` + `6` standard hook targets + `--hook-allowlist`/`hooks pin` remain 100% in P0 `v3.0.0` with exact `v2.1.0` `fail_closed` parity) | Round 2 uncovered 4 critical protocol/design prerequisites (`R2-CRIT-02..05`) plus transport/TLS/OTLP hardening (`R2-HIGH-06`, `R2-MED-01`) requiring dedicated design before implementation: (1) authorable declarative `HookHandler::Policy` (`kind: "policy"`) variant + owned `Box<str>` reason; (2) deterministic `HookRule.rule_id`, per-rule/per-event Claude HTTP routes (`POST /v1/claude/<wire_event>/<rule_id>`), exhaustive per-event `encode_claude_deny` (including `hookEventName`), and narrow CSRF `403` (`Origin` + `Sec-Fetch-Site` only, permitting Undici `Sec-Fetch-Mode`); (3) strict `v2.1.0` `fail_closed` harness alignment (`claude`-only verified) + `hooks dispatch` panic/signal/timeout -> exit `2`; (4) safe macOS UDS peer-cred (`nix`/`LOCAL_PEERCRED`), `$TMPDIR/ag/h.sock`, explicit same-UID threat-model boundary, `CA:false` IP-SAN leaf + hot rotation, pre-accept connection cap, UDS-only per-PID cap, TLS-1.3-only `ring` (no `tls12`), explicit `OTEL_EXPORTER_OTLP_*` override protection, and `WriteRoot` `non_blocking` JSONL. Deferring `agent-gen-hook-server` keeps `v3.0.0` 100% synchronous, clean, and immediately shippable. |

### Per-Consumer Phase 0 Go/No-Go Validation Spikes (Quantitative & Fail-Closed)

| Spike (Task) | Consumers Gated | Quantitative Go/No-Go Threshold & Fail-Closed Branch |
| --- | --- | --- |
| **Spike 0C (`0.2`, P0)** | `1.1` (and all downstream builds) | Scaffolds all `8` workspace members + excluded `tests/trybuild-compile-fail` & `fuzz`, `.cargo/config.toml` `xtask` alias, pinned `[workspace.dependencies]`, `Cargo.lock`, per-crate `clippy.toml`, `deny.toml`, CI workflow (`+1.95` MSRV + default & no-TS feature builds), and 1 negative canary per gate (foreign pub type on `ports`/security surface, `std::fs` in `core`/`engine`, sibling L4 edge, banned crate/feature, non-CLI `with_verified_grant`, `trybuild` failure). **Go:** every gate fails non-zero on its canary and exits `0` cleanly on Linux & macOS CI. |
| **Spike 0B (`0.3`, P0)** | `2.1`, `4.1` (+ conditional `0.6a`/`0.6b`) | Benchmarks `serde_json` custom `Formatter`, `toml_edit 0.22.27` `DocumentMut`, and `serde-saphyr 2.2.0` serializer (`ser_options!`) plus template emission across hard fixtures (`> 80` cols, non-ASCII, block scalar, empty map, float, Codex/Grok TOML merge) against the golden corpus (hosted in `xtask`/matching crate without violating `0.2` bans), writing a `byte_diff_files` receipt and provisional ADR `0.6a`. **Go:** `0` diffs -> **Byte-Parity Mode** (`0.6b` closes no-op); `> 0` diffs -> evaluate minimal custom YAML subset printer OR lock **Explicit v3.0 Re-Baseline ADR** listing every diff class and activating post-`6.4` QMD regeneration Task `0.6b` (blocking `7.1`/`7.4`). |
| **Spike 0A (`0.4`, P0)** | `3.1`, `3.2` | Evaluates `rquickjs 0.15.0` (`features = ["std", "loader"]`) vs `boa_engine 0.22.0` (and subprocess `RLIMIT_AS`/`RLIMIT_CPU` watchdog if needed) with `oxc 0.137.0` on 20 release runs: `while(true){}` stops within `2,000 ms` engine timeout (`<= 2,200 ms` watchdog ceiling, 20/20); 1 GiB loop + native-builtin bombs (`repeat`, `fill`, `ArrayBuffer`, catastrophic regex) trip `set_memory_limit(32 MiB)` with peak RSS `<= 96 MiB` (20/20); pregenerated bindings build on Linux/macOS without `libclang`; 10,000-deep recursion returns `DomainError` (no signal); 1 KLOC cold eval p95 `<= 50 ms`; stripped binary delta `<= 6 MiB`; link-all `--version` median `< 20 ms`; `ts-rs 12.0.0` single-file `.d.ts` fidelity verified. **No-Go:** builds P0 `v3.0.0` cleanly with `--no-default-features --features provider-schemas` (excluding `agent-gen-dsl`, `.ts` returning `6/dsl_unsupported`). |

---

## Security Threat Matrix & Round 2 Adversarial Review Resolution Summary

Every verified `CRITICAL`, `HIGH`, `MEDIUM`, and `LOW` finding from the Round 2 9-agent cross-model review (`43` deduplicated findings; full disposition table in `review.md`) is resolved directly in this design:

- **Rust Soundness & `trust-mint` Feature Unification (`R2-CRIT-01`, `R2-HIGH-03`, `R2-LOW-03`):** Enforced CLI-only `trust-mint` via per-crate `cargo check --locked -p <crate>` for non-CLI crates, `xtask deps`, `xtask purity` AST ban, private `CapabilityLatch`, and workspace-excluded `tests/trybuild-compile-fail`; fixed `pub(super) struct Seal` (`unreachable_pub`), unified `Redacted<str>`/`Redacted<[u8]>` on `private::SecretStorage`, constrained `impl<R: NonSecret> NonSecret for Result<R, DomainError>`, defined `ScopeProof<'a>`, documented leak-hygiene/zeroize boundaries honestly with sink allowlisting, and paired `SecretOrRef<P>` with `WriteTarget<P>`.
- **Broken Crate Pins, APIs & Reuse Gaps (`R2-CRIT-06..08`, `R2-HIGH-05`, `R2-HIGH-08..10`, `R2-HIGH-13`, `R2-MED-05..08`, `R2-LOW-01`):** Upgraded `zip` to `9.9.0` (`deflate-flate2`, `validate_header_consistency`), replaced non-existent `granit` with `serde_saphyr::granit_parser::Parser` `Iterator` + `options!`/`budget!` (`max_anchors: 0`, strict policies, ban `include`/`include_fs`), fixed `minijinja 3.1.0` (`builtins` + `fuel` + `SyntaxConfig` + `env.remove_global("debug")` + calibrated `MAX_FUEL` + `state.consume_fuel`), unified ICU4X (`icu_normalizer` + `icu_casemap` `2.4.0` `compiled_data`), pinned `toml_edit 0.22.27`, fixed `(?!ant-)` with `regex::RegexSet`, upgraded `jsonschema 0.64.1` (`idna`), locked `ts-rs 12.0.0`, adopted `similar 3.1.2`, `base64 0.22.1`, `signal-hook 0.3.18`, `serde_json` custom `Formatter`, `toml_edit::DocumentMut`, and `cargo-public-api`, dropped `nutype`/`winnow`/`globset`/`pub(crate)` `bon`/Windows `cap-std`, added the complete pinned `[workspace.dependencies]` table, pinned `[profile.release] panic = "unwind"`, and removed the hard `1.95` pin from `rust-toolchain.toml`.
- **TS-DSL Sandbox & All-Domain Wiring (`R2-CRIT-09`, `R2-CRIT-10`, `R2-HIGH-05`, `R2-MED-03`):** Wired shared `SpecRef` across all `5` CLI domains unlocking all `6` `define*` + `extendAgent`/`withOverrides` helpers; added `oxc 0.137` AST validation/rewrite of `"artagon-agent-gen"` named imports + confined `ReadRoot` `./` imports (`<= 1 MiB`, `<= 32` files, cycle-checked); pinned `rquickjs` `features = ["std", "loader"]` banning `rust-alloc`/`allocator`/`bindgen`/`full`/`dyn-load`; kept VM loader strictly null + microtask drain + `is_proxy`-first own-data extraction + sparse-array cap.
- **Confined FS, Archives, JSON Escaping & Hooks (`R2-CRIT-04`, `R2-CRIT-11`, `R2-HIGH-04`, `R2-HIGH-11`, `R2-HIGH-12`, `R2-MED-04`):** Restored `check_root_ancestors`, descendant `st_dev == root_dev`, off-worktree never-unlink `File::try_lock()` lockfiles with post-lock inode verification, and explicit `RenameFlags::NOREPLACE` vs lock-verified existing-target overwrite branches; added upstream cumulative TAR/gzip decoded-stream caps, PAX accept/ignore/reject classification, and full `v2.1.0` forbidden archive policies; fixed UTF-16 surrogate-pair JSON escaping for `> U+FFFF` + `&RawValue` `depth <= 64` + post-unescape duplicate keys; aligned standard hook `fail_closed` strictly with `v2.1.0` (`claude`-only); specified user-scope-only `--hook-allowlist` + `hooks pin`; and enumerated D5 YAML 1.1 classes with frontmatter-resilient security scans.
- **Flexible CLI, Cutover & Workspace Right-Sizing (`R2-HIGH-01`, `R2-HIGH-02`, `R2-HIGH-07`, `R2-HIGH-14..17`, `R2-MED-09`, `R2-MED-10`, `R2-LOW-02`):** Right-sized to `8` crates / `7` ports with explicit normal/dev dependency columns, added `.cargo/config.toml` `xtask` alias and `verify-coverage` JSON branch gate, unified `11` agents / `12` MCP on `const HarnessDescriptor` + `DataDrivenJsonMcpEmitter` + `McpToolGroupsCatalog`, added `agent-gen lint`, `skills unpack`/`apm`, extended `PluginBundle`, `--dry-run`/`--diff`/`--prune`, `validate --migration-audit`, `TerminalSafe` on text `stdout`, exact `agent-gen.py` cutover discovery + 6-key JSON + POSIX `__main__` `os.execv`, and deferred the persistent hook daemon cleanly under Decision D7.

---

## Risks

| Risk | Severity | Mitigation |
| --- | --- | --- |
| Byte-parity drift against Python `v2.1.0` causes `check` exit `10` or shifts SHA-256 hook pins | HIGH | Quantitative Spike 0B (`0.3`) benchmarks `serde_json`, `toml_edit 0.22.27`, and `serde-saphyr` serializer against the golden corpus, locking provisional ADR `0.6a` and activating post-`6.4` QMD re-baseline (`0.6b`) + `hooks pin` rotation if needed. |
| `rquickjs 0.15` native builtins evade interrupt handlers or `oxc`'s rolling N-2 MSRV policy creates upgrade drag | HIGH | Spike 0A (`0.4`) tests native-builtin bombs (`repeat`, `fill`, `ArrayBuffer`, catastrophic regex) under `set_memory_limit(32 MiB)` with `rust-alloc`/`allocator`/`bindgen` banned, requires a subprocess `RLIMIT_AS`/`RLIMIT_CPU` watchdog fallback if needed, and isolates `agent-gen-dsl` behind default-on feature `ts-dsl` so P0 builds cleanly on No-Go; `oxc 0.137.0` (`MSRV 1.94`) is pinned in `Cargo.lock`. |
| Cargo feature unification pulls `trust-mint`, `serde-saphyr/include`, `rquickjs/rust-alloc`, `minijinja/debug`, `serde_json/arbitrary_precision`, or async crates | HIGH | `deny.toml` `[[bans.features]]` + `[[bans.deny]]` + per-crate `cargo check --locked -p <crate>` for all non-CLI crates + workspace-excluded `trybuild` + `xtask purity` AST bans + CI `cargo tree --locked -p agent-gen-cli -e normal,build,features` across default and `--no-default-features --features provider-schemas`. |
| Uncooperative concurrent writers race CAS renames or non-ext4/APFS Linux mounts reject `RENAME_NOREPLACE` | MEDIUM | Off-worktree never-unlink `File::try_lock()` lockfiles with post-lock inode verification + two-phase batch preflight + explicit `RenameFlags::NOREPLACE` (mapping `ENOSYS`/`EINVAL`/`EOPNOTSUPP` fail-closed to `5/io_config_error`) vs lock-verified `lstat`/hash `renameat` for existing targets, documenting honestly that kernel CAS applies to cooperating writers. |
| Installed Python `.venv/bin/agent-gen` shadows Rust `v3.0.0` binary on `PATH` during cutover | MEDIUM | `agent-gen.py` resolves strictly `AGENT_GEN_BIN` -> `rust/agent-gen-rs/target/release/agent-gen` and verifies `--version == agent-gen 3.0.0` (never unverified `PATH` fallback); cutover tests run with both Python and Rust commands on `PATH` and verify `3.0.0` identity in `packages/artagon-agent-gen/tests/test_golden_v1_baseline.py`. |
