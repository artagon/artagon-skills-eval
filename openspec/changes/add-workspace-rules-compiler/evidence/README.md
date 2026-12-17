# Evidence Index: `add-workspace-rules-compiler`

| Artifact / Check | Source / Command | Status |
| --- | --- | --- |
| Task `2.1` OpenSpec Change 2 (`workspace-rules-compiler`) | `make openspec-check` (`openspec validate --all --strict --json`: `2.4.0`, `9 passed, 0 failed, 0 warnings`) | verified |
| Task `2.3` Pure `codex_execpolicy.py` + property tests | `pytest packages/artagon-agent-gen/tests/test_codex_execpolicy.py packages/artagon-agent-gen/tests/test_v21_templates_domain.py packages/artagon-agent-gen/tests/test_module_budgets.py --fail-on-skip` (`74 passed`), `make check REQUIRE_CODEX=1` (`exit 0`) | verified |
| Task `2.2` Pure `workspace_rules.py` + property/schema tests | `pytest packages/artagon-agent-gen/tests/test_workspace_rules_domain.py packages/artagon-agent-gen/tests/test_codex_execpolicy.py packages/artagon-agent-gen/tests/test_v21_templates_domain.py packages/artagon-agent-gen/tests/test_module_budgets.py --fail-on-skip` (`83 passed`), `make security`, `make check REQUIRE_CODEX=1` (`exit 0`) | verified |
| Task `2.4` Confined WAL shell, Codex engine, lazy CLI (Checkpoint E) | `make agent-gen-test` (`1193 passed`, `85.42%` pure branch ratio), `make test-rust-e2e` (`5 passed`), `make check REQUIRE_CODEX=1`, `nix build .#checks.aarch64-darwin.offline --no-link` (`exit 0`) | verified |
| Task `2.5` `authoring/rules/` + negative parity matrix + shadow-run | Normalization commit `64552c1` + `pytest tests/test_repo_rule_invariants.py --fail-on-skip` (`11 passed`) + `make check REQUIRE_CODEX=1` (`exit 0`) + `actionlint` (`exit 0`) | verified |
| Task `2.6` Cutover + atomic `2.2.0` bump + `release.yml` `verify-codex-rules` (Checkpoint F) | Double idempotent compile + wheel & Nix `2.2.0` + `actionlint` + `nix build .#checks.aarch64-darwin.offline --no-link` (`exit 0`) + `make gate REQUIRE_CODEX=1` (`3663 passed`, `90.54%`) | verified |
| Task `2.7` Scoped legacy retirement + spec promotion | `scripts/check_codex_rules.py` deleted; `--check loc` retained & `--check rules` retired (`exit 2`); `openspec/specs/workspace-rules-compiler/spec.md` promoted (`10 passed, 0 warnings`); `make check-diff` (`exit 0`); `make gate REQUIRE_CODEX=1` (`3660 passed`, `90.54%`) | verified |
| Final NTM swarm council review (`final-council`) | 3-model read-only council via `.agents/skills/ntm-swarm/scripts/ntm-swarm.sh` + Agent Mail | not run |
