# Rust Workspaces (`rust/`)

Dedicated isolated Cargo workspaces under `rust/` keep root `[tool.uv.workspace] members = ["packages/*"]` Python-only for `uv` and isolate independent MSRV and `deny.toml` security profiles.

## Active Workspaces

- `rust/agent-gen-hooks-rs/`: POSIX hook-policy runtime (`Edition 2024`, MSRV `1.89`, `unsafe_code = "forbid"`, `panic = "unwind"`, `publish = false`).
  - `crates/hook-policy`: pure zero-I/O L1 domain and evaluator (`MAX_POLICY_IR_BYTES = 1 << 20`, `clippy.toml` I/O ban).
  - `crates/hook-ipc`: L2 synchronous POSIX IPC and confined FS (`agent-gen-hook-dispatch`).
  - `crates/hook-server`: L3 async UDS/TLS 1.3/HTTP/stdio daemon (`agent-gen-hooks`).

## Verification Gates

- `cargo fmt --manifest-path rust/agent-gen-hooks-rs/Cargo.toml --all -- --check`
- `cargo clippy --manifest-path rust/agent-gen-hooks-rs/Cargo.toml --workspace --all-targets --locked -- -D warnings`
- `uv run --frozen python scripts/run_cargo_deny.py --mode offline` (and `--mode online` in CI / `make gate`)
- `cargo test --manifest-path rust/agent-gen-hooks-rs/Cargo.toml --workspace --locked`
- `cargo test --manifest-path rust/agent-gen-hooks-rs/Cargo.toml --locked -p hook-ipc --features client-http`
- `cargo test --manifest-path rust/agent-gen-hooks-rs/Cargo.toml --locked -p hook-server --features otlp`
