# Evidence Index: `integrate-agent-gen-workspace`

| Artifact / Check | Source / Command | Status |
| --- | --- | --- |
| Polyglot design convergence | Council Rounds 1–10 (`Claude Fable`, `Codex Sol`, `Codex Astra 6.3`) — `3/3 APPROVE`, `0C/0H/0M/0L` | verified |
| Baseline `0.1` (`OpenSpec 2.4.0` + `make gate REQUIRE_CODEX=1`) | `make gate REQUIRE_CODEX=1`, `make openspec-check` | verified |
| Task `1.1` Nix split, `run_cargo_deny.py`, pre-B Rust spike | `nix build .#checks.<system>.offline`, `pytest tests/packaging tests/test_run_cargo_deny.py --fail-on-skip` | not run |
| Task `1.2` Release version gate (9-Python baseline) | `pytest tests/packaging/test_release_versions.py --fail-on-skip` | not run |
| Task `1.3` Ported 6 Python `ast-grep` rules | `make ast` | not run |
| Task `1.4` Atomic polyglot import & Checkpoint C | Full Checkpoint C Python + Rust + Nix suite | not run |
| Task `1.5` Launchers & sdist probes | `pytest tests/integration/test_external_repo_targeting.py --fail-on-skip` | not run |
| Task `1.6` CI, Rust tarballs, Makefile, pure branch coverage | `make gate REQUIRE_CODEX=1` | not run |
| Task `1.7` Harness/skill parity & root marketplace | `pytest tests/integration tests/test_root_marketplace_manifests.py --fail-on-skip` | not run |
| Task `1.8` Spec promotion, reconciled `rust-agent-gen-v3`, sealed manifest | `openspec validate --all --strict --json`, `make gate REQUIRE_CODEX=1`, `nix build .#checks.<system>.offline` | not run |
