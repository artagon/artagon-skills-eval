# Design: Polyglot `agent-gen` Workspace Integration (Python + Rust Hooks)

## Architectural Summary

This change integrates `artagon-agent-gen` (`2.1.0`, Hybrid Python Wave 0–2C) and `agent-gen-hooks-rs` (`0.1.0`, isolated Rust Cargo workspace) from pinned `artagon/artagon-scripts` commit `02361f63286e6022cafbd6ae6eceaa93dfe24286` via explicit-path `git archive` without mutating any external checkout.

### Key Module & Packaging Boundaries

1. **Python Workspace (`packages/artagon-agent-gen/`):**
   - Root `[tool.uv.workspace].members = ["packages/*"]` stays Python-only.
   - Root `[project].dependencies` stays unchanged (`artagon-eval-core`, `artagon-eval-skills`); optional extra `agent-gen = ["artagon-agent-gen>=2.1.0,<3"]` is added outside `all-adapters`; `packages/artagon-agent-gen/pyproject.toml` is the sole owner of `[project.scripts].agent-gen`.
   - Zero Python cross-imports between `artagon_agent_gen` and `artagon_eval_*`, enforced by 13 `import-linter` contracts and `boundary_check.py`.
   - Self-contained root `conftest.py` provides `--fail-on-skip` and 4 Hypothesis profiles (`dev`, `ci`, `thorough`, `nightly` with `deadline=None`). Member `tests/test_spdx_license_policy.py` keeps pure SPDX unit tests executable in extracted sdists and Nix `agentGenTestEnv`, while installed-closure license verification lives in root `tests/packaging/test_license_guard.py`.
2. **Isolated Rust Workspace (`rust/agent-gen-hooks-rs/`):**
   - Edition 2024, MSRV `1.89`, `unsafe_code = "forbid"`, `panic = "unwind"`, `publish = false`.
   - Crates: `hook-policy` (pure zero-I/O evaluator, `MAX_POLICY_IR_BYTES = 1 << 20`), `hook-ipc` (`agent-gen-hook-dispatch`), `hook-server` (`agent-gen-hooks`).
   - Isolated from future `rust/agent-gen-rs/` (MSRV `1.95`, zero-async/TLS/HTTP `deny.toml`).
3. **Collision-Free Nix Closures (`flake.nix`, `nix/locked-versions.json`):**
   - `skilloptPython = python.override { packageOverrides = final: prev: { markdown-it-py = markdownItPy3Pkg; }; }` (`3.0.0`) builds `artagon-eval-skillopt` and its transitive `typer -> rich` graph with zero collision against `agentGenPkg` on standard `py` (`markdown-it-py 4.0.0`).
   - Both `packages.<system>.agent-gen` and `agentGenTestEnv` use `python.withPackages` so isolated `python -P -I -B -m artagon_agent_gen.shell.loaders.dsl_worker` (`env={}`) resolves cleanly.
   - `packages.<system>.agent-gen-hooks` uses `pkgs.rustPlatform.buildRustPackage` with `cargoLock.lockFile` and `doCheck = true`.
4. **Hardened Cross-Language Security (`A01`–`A06`, `SOL-9`, `A10`, `A13`–`A15`):**
   - `_delegate.py`: `len(parents) >= 7` + verified checkout markers, POSIX `symlink(7)`-accurate validation (trusted owner + protected parent on symlinks, `mode & 0o022 == 0` on real directories and canonical `O_NOFOLLOW` regular target), `os.execve` / `subprocess.run(..., env=allowlisted_env)` stripping metered keys, deployment-bound dispatcher path.
   - `policy_ir.py`: `MAX_POLICY_IR_BYTES` (`1 << 20`) check before write.
   - Dirfd `O_DIRECTORY | O_NOFOLLOW` trust-file and read/write root acquisition, metadata-only drift diagnostics in shared drift builder, fail-closed `dsl_worker` `setrlimit`/bounded pipes/`killpg`, no-clobber absent hook writes + `(root_dev, root_ino)` lock, non-filterable `--provider-schemas` (`31` non-symlink schemas), `walk_report` explicit skips, and 4-module cold-start probes.

## Canonical `agent-gen-cli` Requirement & Scenario Header Table

Used verbatim across Change 1 (`agent-gen-cli`), promoted `openspec/specs/agent-gen-cli/spec.md`, and reconciled `openspec/changes/rust-agent-gen-v3/specs/agent-gen-cli/spec.md` (Task `1.8`) so `openspec validate --all --strict --json` emits zero `"Archive would refuse"` notices:

| # | Requirement Header | `rust-agent-gen-v3` Delta |
| --- | --- | --- |
| 1 | `Workspace-integrated Tier-2+3 Python package with isolated sdist/wheel contract` | `MODIFIED` (renamed from legacy single-repo header in both specs) |
| 2 | `Untouched sibling runtime, standalone package, and shell boundaries` | unchanged |
| 3 | `Strict FCIS layering and Tier-2+3 quality gates` | `MODIFIED` |
| 4 | `Preserved top-level CLI verb grammar, lazy subcommand groups, and root trust flags` | `MODIFIED` |
| 5 | `Lazy cold-start CLI isolation and dual-channel output` | `MODIFIED` |
| 6 | `Unified \`ExitCode(IntEnum)\` with crash-from-drift separation` | `MODIFIED` |
| 7 | `Breaking \`agent-gen/v2\` wire schema and required discriminator tags` | `MODIFIED` |
| 8 | `Fail-closed executable trust and TOCTOU-free Python DSL loading` | `MODIFIED` |
| 9 | `Confined \`dir_fd\` I/O, structural TOML ownership, and zero-leak redaction` | `MODIFIED` |
| 10 | `Pure \`agentskills.io\` naming, sidecar, compliance scanner, and APM models` | `MODIFIED` |
| 11 | `Pure command, rule, 8-format plugin manifest, marketplace, and bundle models` | `MODIFIED` |
| 12 | `Confined skill emitters and safe stdlib archive packer/unpacker` | `MODIFIED` |
| 13 | `Operator-trust hook emitters and command, rule, and 8-manifest plugin emitters` | `MODIFIED` |
| 14 | `Extended MCP and agent harness emitters` | `MODIFIED` |
| 15 | `\`31/31\` verbatim schema provenance, emitted-artifact coverage, and \`plugins/artagon-qmd\` cutover` | `MODIFIED` |
| 16 | `Canonical in-repo Python Tier-2+3 reference after harness-eval extraction` | unchanged |
| 17 | `Hybrid AST Markdown, link, security, and schema linter (\`agent-gen lint\`)` | `MODIFIED` (retains base scenario in `rust-agent-gen-v3`) |
| 18 | `Hybrid \`hook-policy/v1\` IR emission and hardened Rust runtime delegation` | unchanged |

## Alternatives Rejected

- **Single shared `python312Packages` closure for both `skillopt` and `agent-gen`:** Rejected because `artagon-eval-skillopt` requires `markdown-it-py>=3.0.0,<4` while `py.rich` in pinned `nixpkgs` pulls `markdown-it-py 4.0.0`.
- **Root Cargo workspace or `packages/agent-gen-hooks-rs`:** Rejected to keep `members = ["packages/*"]` Python-only for `uv` and isolate `hook-server` async/TLS/OTLP crates from future `rust/agent-gen-rs/`'s MSRV `1.95` + zero-async `deny.toml`.
- **`PYTHONPATH`-only Nix wrapping for `agent-gen`:** Rejected because isolated `python -P -I -B` (`env={}`) ignores `PYTHONPATH`.
