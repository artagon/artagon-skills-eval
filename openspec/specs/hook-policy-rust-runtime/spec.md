# hook-policy-rust-runtime Specification

## Purpose
Isolated Rust hook-policy Cargo workspace (`rust/agent-gen-hooks-rs/`) delivering `agent-gen-hooks` and `agent-gen-hook-dispatch` with cross-language `hook-policy/v1` schema parity, 4-graph `cargo-deny` supply-chain enforcement, hermetic Nix packaging, and prebuilt-only E2E verification.

## Requirements

### Requirement: Isolated Rust hook-policy Cargo workspace under `rust/agent-gen-hooks-rs/`
`rust/agent-gen-hooks-rs/` SHALL be maintained as an isolated Cargo workspace (Edition 2024, MSRV `1.89`, `unsafe_code = "forbid"`, `panic = "unwind"`, `publish = false`) containing `hook-policy`, `hook-ipc`, and `hook-server` crates producing `agent-gen-hooks` and `agent-gen-hook-dispatch`.

#### Scenario: Rust workspace compiles cleanly with strict lints and zero uv coupling
- GIVEN the repository root with Python-only `members = ["packages/*"]` and `rust/agent-gen-hooks-rs/`
- WHEN `cargo fmt --check`, `cargo clippy --workspace --all-targets --locked -- -D warnings`, and `cargo test --workspace --locked` run
- THEN all three crates and both binaries SHALL build and pass with zero warnings and zero `uv` workspace interference.

### Requirement: Cross-language `hook-policy/v1` schema and `MAX_POLICY_IR_BYTES` parity
`rust/agent-gen-hooks-rs/schemas/hook-policy.v1.schema.json` SHALL remain byte-identical to `packages/artagon-agent-gen/src/artagon_agent_gen/data/schemas/hook-policy.v1.schema.json`, and both runtimes SHALL enforce `MAX_POLICY_IR_BYTES = 1 << 20`.

#### Scenario: Schema byte identity and exact wire-size boundary pass across Python and Rust
- GIVEN both schema files and serialized `hook-policy/v1` IR payloads of `1048576` and `1048577` bytes
- WHEN `tests/integration/test_hook_policy_schema_parity.py` and wire-size boundary tests execute
- THEN both schemas SHALL match byte-for-byte, `1048576` bytes SHALL succeed, and `1048577` bytes SHALL fail closed on both runtimes.

### Requirement: Version-aware 4-graph `cargo-deny` and locked feature-matrix verification
`scripts/run_cargo_deny.py` SHALL support pinned `cargo-deny 0.19.6` and `>= 0.20` flag layouts across all four workspace-qualified feature graphs (`default`, `hook-ipc/client-http`, `hook-server/otlp`, `--all-features`) without `-p`, alongside locked feature tests.

#### Scenario: Offline and online 4-graph `cargo-deny` plus locked HTTPS and OTLP crate tests pass
- GIVEN `rust/agent-gen-hooks-rs/Cargo.toml` and `deny.toml`
- WHEN `scripts/run_cargo_deny.py` runs in offline and online modes and locked `-p hook-ipc --features client-http` and `-p hook-server --features otlp` tests run
- THEN all four feature graphs SHALL pass policy checks and both `tests/https.rs` and `tests/transports.rs` OTLP tests SHALL execute and pass.

### Requirement: Hermetic Nix `buildRustPackage` derivation and prebuilt-only E2E verification
`flake.nix` SHALL build `packages.<system>.agent-gen-hooks` offline via `pkgs.rustPlatform.buildRustPackage` excluding `target/` and `fuzz/`, and cross-language `rust_e2e` tests SHALL support fail-closed prebuilt-only execution (`AGENT_GEN_HOOKS_NO_BUILD=1`).

#### Scenario: Offline Nix build and prebuilt-only Python-to-Rust UDS E2E round-trip pass
- GIVEN the locked Cargo workspace and built `agent-gen-hooks` / `agent-gen-hook-dispatch` binaries
- WHEN `nix build .#packages.<system>.agent-gen-hooks` and `AGENT_GEN_HOOKS_NO_BUILD=1 pytest -m rust_e2e --fail-on-skip` run
- THEN Nix SHALL install both binaries offline and the prebuilt-only E2E suite SHALL complete UDS compile, pin, and dispatch without invoking `cargo`.
