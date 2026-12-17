# Evidence Index: `integrate-agent-gen-workspace`

| Artifact / Check | Source / Command | Status |
| --- | --- | --- |
| Polyglot design convergence | Council Rounds 1–10 (`Claude Fable`, `Codex Sol`, `Codex Astra 6.3`) — `3/3 APPROVE`, `0C/0H/0M/0L` | verified |
| Baseline `0.1` (`OpenSpec 2.4.0` + `make gate REQUIRE_CODEX=1`) | `make gate REQUIRE_CODEX=1`, `make openspec-check` | verified |
| Task `1.1` Nix split, `run_cargo_deny.py`, pre-B Rust spike | `nix build .#checks.aarch64-darwin.offline --no-link`, `pytest tests/packaging tests/test_run_cargo_deny.py --fail-on-skip` (`108 passed`), clean-export MSRV `1.89` + 4-graph `run_cargo_deny.py` (`46 passed`) | verified |
| Task `1.2` Release version gate (9-Python baseline) | `pytest tests/packaging/test_release_versions.py --fail-on-skip` (`6 passed`), `make check-fast REQUIRE_CODEX=1` | verified |
| Task `1.3` Ported 6 Python `ast-grep` rules | `make ast` (`19 passed; 0 failed`, `0` scan errors), `make rules-check REQUIRE_CODEX=1` | verified |
| Task `1.4` Atomic polyglot import & Checkpoint C | `uv lock --check`, Rust fmt/clippy/offline 4-graph `cargo-deny`/`cargo test` (`47+15+14`), prebuilt `rust_e2e` (`5 passed`), `pytest` (`3577 passed`, `90.66%`), `typing` (`10 passed`), `bandit` (`0 Medium/High`), sdist (`1156 passed`), 4-mode `--fail-on-skip`, 6 `ast-grep` probes, `nix build` (`agent-gen`, `agent-gen-hooks`, `offline`) | verified |
| Task `1.5` Launchers & sdist probes | `pytest tests/integration/test_external_repo_targeting.py packages/artagon-agent-gen/tests/test_v2_cli.py tests/packaging/test_nix_staging.py --fail-on-skip` (`127 passed`), sdist `python3 -I` probes, `nix build .#checks.aarch64-darwin.offline --no-link`, standalone `git archive` probe | verified |
| Task `1.6` CI, Rust tarballs, Makefile, pure branch coverage | `pytest tests/test_check_branch_coverage.py tests/test_makefile.py tests/packaging/test_release_versions.py --fail-on-skip` (`24 passed`), `make gate REQUIRE_CODEX=1` (`85.91% >= 85%` pure branch ratio, `3594 passed` at `90.63%`) | verified |
| Task `1.7` Harness/skill parity & root marketplace | `pytest tests/integration tests/test_root_marketplace_manifests.py --fail-on-skip` (`55 passed`), `nix build .#checks.aarch64-darwin.offline --no-link` | verified |
| Task `1.8` Spec promotion, reconciled `rust-agent-gen-v3`, sealed manifest | `make openspec-check` (`2.4.0`, `8 passed, 0 failed, 0 warnings`, zero archive refusals), sealed `docs/IMPORT_MANIFEST.json`, `nix build .#checks.aarch64-darwin.offline --no-link`, `make gate REQUIRE_CODEX=1` (`3611 passed`, `90.64%`) | verified |
| Checkpoint D NTM swarm council implementation review (Rounds 1–4) | 4-round read-only council via `.agents/skills/ntm-swarm/scripts/ntm-swarm.sh` + Agent Mail (`YellowOak`, `PurpleFox`, `TealMouse`); converged to **`0 Critical / 0 High`** at `5f86784`, Round 4 medium/low polish verified & manifest resealed (`611` outputs) | verified |
