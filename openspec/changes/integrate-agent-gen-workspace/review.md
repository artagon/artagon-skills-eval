# Review Log: `integrate-agent-gen-workspace`

## Design-Phase Council Review (Pre-Implementation)

- **Scope:** Polyglot Python + Rust integration plan (`Rounds 1–10`) reviewed by `Claude Fable`, `Codex Sol`, and `Codex Astra 6.3`.
- **Result:** Converged unanimously (`3/3 APPROVE`, `0 Critical / 0 High / 0 Medium / 0 open Low`).

## Checkpoint D Implementation Council Review (`ckpt-d-council`, Rounds 1–4)

Sole coordinator `IcyFox` operated a read-only 3-model adversarial council (`claude-fable-5-2@high` `YellowOak`, `gpt-6.2-sol@high` `PurpleFox`, `gpt-6.3-astra@high` `TealMouse`) exclusively through `.agents/skills/ntm-swarm/scripts/ntm-swarm.sh` over Agent Mail (`tree-verify` confirmed `verified_intact`, `mutations=none` on every round; cleanly torn down after Round 4 convergence).

| Round | Reviewed Commit | Fable (`YellowOak`) | Sol (`PurpleFox`) | Astra (`TealMouse`) | Disposition |
| --- | --- | --- | --- | --- | --- |
| Round 1 | `7323886` | `NEEDS_FIX` (`0C/3H/3M/3L`) | `NEEDS_FIX` (`0C/4H/7M/1L`) | `NEEDS_FIX` (`0C/7H/9M/0L`) | All 26 deduplicated clusters fixed & committed (`6a06c84`) |
| Round 2 | `6a06c84` | `NEEDS_FIX` (`0C/1H/1M/3L`) | `NEEDS_FIX` (`0C/1H/4M/0L`) | `NEEDS_FIX` (`0C/4H/8M/1L`) | All 15 deduplicated clusters fixed & committed (`e788fb2`) |
| Round 3 | `e788fb2` | `APPROVE_WITH_NITS` (`0C/0H/2M/2L`) | `NEEDS_FIX` (`0C/1H/3M/0L`) | `NEEDS_FIX` (`0C/2H/6M/1L`) | All 11 deduplicated clusters fixed & committed (`5f86784`) |
| Round 4 | `5f86784` | `APPROVE_WITH_NITS` (`0C/0H/2M/2L`) | `NEEDS_FIX` (`0C/0H/4M/1L`) | `NEEDS_FIX` (`0C/0H/5M/1L`) | **Converged `0 Critical / 0 High` across all 3 lanes**; remaining Medium/Low polish applied directly before Epic E2 |

### Key Finding Clusters Closed Across Rounds 1–4

| Cluster | Severity | Summary | Status |
| --- | --- | --- | --- |
| `C-H1` / `R2-H1` / `R3-M7..M8` | high | Relative `path_globs` vs absolute paths, `cwd`/ancestor matching, relative payload joining, missing-`cwd` fail-closed `ValidationFailed`, compile-time normalized POSIX + Unicode `Cc` parity, and cwd-anchored relative-glob warning | fixed (project-root evaluator parameter tracked as follow-up) |
| `C-H2` / `C-M2` | high | Fail-closed hooks dispatcher trust propagation (`try_resolve_hooks_binary`) and hop-by-hop symlink parent/owner validation (`_resolve_trusted_hop_by_hop`) | fixed |
| `C-H3` / `C-H5` / `R2-H2..H3` / `R3-H1..H2` | high | `release.yml` Rust `1.95.0` `--target` pin, constraints-only first-party candidate wheel installs (`-c`), shared `direct_url.json`/`SHA256SUMS` provenance verification across all jobs, non-eager readiness polling, `policy_block` vs `dispatch_fail_closed` UDS oracle + stopped-server negative control | fixed |
| `C-H4` / `C-M8` / `R2-M2` | high | Linux `0o777` symlink trust probe fix and strict Nix CI `sandbox = true` + `sandbox-fallback = false` | fixed |
| `C-H6` / `C-M10` | high | Semantic reconciliation of `rust-agent-gen-v3` D7 sibling runtime ownership + Task `7.4` proof and `integrate-agent-gen-workspace/design.md` `MODIFIED` table | fixed |
| `C-H7..H11` / `R2-H4..H5` / `R4-M1..M3` | high | Spawn-free `confined_fs.rs` + `CasConflict` bounded contention, real packaged-environment pass + deliberate-skip probes (`ci.yml`, `flake.nix`), `PYTHONOPTIMIZE=1`-safe exact receipts with `tee` + portable `mktemp`, strict 1:1 SPDX license metadata precedence, `O_NONBLOCK` zero-thread Rust readiness with 1-byte reads + top-of-loop deadline, policy-bound `cargo-deny` advisory DB freshness, full-report branch coverage validation before `--path-prefix`, and DSL process-group sweep on timeout + success paths | fixed |
