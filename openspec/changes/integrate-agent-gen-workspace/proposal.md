## Why

`artagon-skills-eval` and `artagon-agent-gen` (Hybrid Python CLI plus Rust hook-policy runtime) share harness definitions, skill compliance rules, Nix offline verification, and release automation, yet live in separate repositories. Integrating Hybrid Python `packages/artagon-agent-gen/`, isolated Rust Cargo workspace `rust/agent-gen-hooks-rs/`, and the reconciled `openspec/changes/rust-agent-gen-v3/` roadmap from `artagon/artagon-scripts` commit `02361f63286e6022cafbd6ae6eceaa93dfe24286` creates one auditable polyglot monorepo while preserving package independence and zero cross-imports.

## What Changes

- **ADDED `agent-gen-cli` capability:** Import Hybrid `packages/artagon-agent-gen/` (`2.1.0`, 12 runtime deps, sole owner of `[project.scripts].agent-gen`, 11 agent targets, 12 MCP providers, AST `lint`/SARIF, 31 embedded provider schemas, `hook-policy/v1`, Rust delegation) as a decoupled Python workspace member with 8 security hardenings (`A01`–`A06`, `SOL-9`, `A10`, `A13`–`A15`), root `conftest.py`, zero symlinks, pure SPDX sdist tests, and standalone launchers.
- **ADDED `hook-policy-rust-runtime` capability:** Import isolated Cargo workspace `rust/agent-gen-hooks-rs/` (Edition 2024, MSRV `1.89`, `unsafe_code = "forbid"`, crates `hook-policy`, `hook-ipc`, `hook-server`; binaries `agent-gen-hooks` and `agent-gen-hook-dispatch`), version-aware 4-graph `scripts/run_cargo_deny.py`, Nix `buildRustPackage`, and prebuilt-only cross-language E2E verification.
- **MODIFIED `eval-adapters-and-release` capability:** Extend release automation and `scripts/check_release_versions.py` across three independent version groups (`eval` 9 Python packages, `agent-gen` 10th Python package, `agent-gen-hooks-rs` Linux/macOS checksummed POSIX tarballs), unified `SHA256SUMS`, and a polyglot consumer verification matrix before publish.
- **Collision-free Nix closures & CI:** Split `skilloptPython` (`markdown-it-py 3.0.0`) from standard `py` (`markdown-it-py 4.0.0`) in `flake.nix`, build `agent-gen` via `python.withPackages` for `-P -I -B` DSL workers, and expand CI across Linux and native macOS.
- **Future roadmap import (Task `1.8`):** Promote `agent-gen-cli` and `hook-policy-rust-runtime` specs, import and semantically reconcile `openspec/changes/rust-agent-gen-v3/` (`0/32` unchecked, targeting `rust/agent-gen-rs/`), and seal `docs/IMPORT_MANIFEST.json`.
- **Unchanged boundaries:** Root `[project].name` remains `artagon-skills-eval`; `[project].dependencies`, `all-adapters`, `plugin.json`, `apm.yml`, and exported `skills/` remain unchanged; zero Python cross-imports exist between `artagon_agent_gen` and `artagon_eval_*`.

## Success criteria

- `openspec validate --all --strict --json` reports zero errors, zero warnings, and zero `"Archive would refuse"` notices across all specs and changes.
- `uv lock --check`, `make gate REQUIRE_CODEX=1`, pure `>= 85%` branch coverage on `packages/artagon-agent-gen`, all 13 `import-linter` contracts, and all ported `ast-grep` rules pass.
- Rust `fmt`, `clippy --workspace --all-targets --locked -- -D warnings`, 4-graph `scripts/run_cargo_deny.py`, locked feature tests (`client-http`, `otlp`), and `AGENT_GEN_HOOKS_NO_BUILD=1 pytest -m rust_e2e --fail-on-skip` pass.
- `nix build .#packages.<system>.agent-gen`, `nix build .#packages.<system>.agent-gen-hooks`, and `nix build .#checks.<system>.offline` pass offline with single `markdown-it-py` per closure and zero holdouts/symlinks/`target` artifacts.
- `docs/IMPORT_MANIFEST.json` seals all imported and transformed outputs with zero missing or extra paths.
