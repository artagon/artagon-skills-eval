## Why

Repository-native instruction rules under `.claude/rules/*.md`, `.agents/rules/*.md`, and `.codex/rules/*.rules` are currently hand-maintained across three sibling directories and verified by bespoke Python scripts (`scripts/check_repo_rules.py --check rules` and `scripts/check_codex_rules.py`). Adding a declarative `rule-gen/v2` workspace-rules and Codex Starlark `execpolicy` compiler inside `packages/artagon-agent-gen` (version `2.2.0`) provides one auditable authoring source under `authoring/rules/`, crash-safe transactional emission with metadata-only drift redaction, anti-self-weakening repository policy enforcement, and an offline release gate without breaking `v2.1` contracts.

## What Changes

- **ADDED `workspace-rules-compiler` capability (`packages/artagon-agent-gen`, `rule-gen/v2`):**
  - Pure frozen domain ADTs in `domain/templates/codex_execpolicy.py` (`RuleSlug`, `CodexPrefixRule`, `CodexExecPolicyBundle`, deterministic `shlex.join` Starlark rendering) and `domain/templates/workspace_rules.py` (`WorkspaceRuleBundle`, `WorkspaceRulePolicy`, discriminated `ClaudeActivation` / `AgyActivation`, `FileBody`, pre-write policy and path-hygiene checks) with zero `yaml` or filesystem imports.
  - Bounded YAML loader (`shell/loaders/rules.py`) enforcing file-byte caps, nesting depth `<= 32`, pre-construction node budget `<= 4096`, scalar-only keys, and semantic duplicate-key rejection.
  - Transactional dirfd-confined compiler (`shell/templates/workspace_rules.py`) limited exclusively to `.claude/rules/*.md`, `.agents/rules/*.md`, and `.codex/rules/*.rules` (`AGENTS.md`, `CLAUDE.md`, `AGENT.md` strictly out of bounds), shallow `fstatat` inventory, metadata-only drift redaction (`ExitCode.DRIFT = 10`), durable write-ahead recovery journal with unconditional `fsync(state_dir_parent_fd)` under writer `flock`, and staged `0o600` Codex `execpolicy` engine checks (`timeout=30`, `--`).
  - Lazy CLI group `agent-gen rules {compile,check,validate,schema}` registered in `RootLazyGroup`, preserving `v2.1` cold-start isolation, `rule-gen/v1`, `KebabSlug`, all `v2.1` goldens, and all `31/31` embedded provider schemas.
- **Canonical authoring & cutover (`authoring/rules/`):**
  - Author `authoring/rules/{bundle.yaml,policy.yaml,bodies/*.md}` covering all 8 Markdown rules and both Codex `execpolicy` bundles, plus `tests/test_repo_rule_invariants.py` with a mapped old-vs-new negative parity matrix.
  - Land atomic `2.2.0` release bump together with the SHA-256-pinned offline `verify-codex-rules` release workflow job gating `publish`.
  - Retire ONLY `scripts/check_repo_rules.py --check rules` and delete `scripts/check_codex_rules.py`, permanently retaining `scripts/check_repo_rules.py --check loc` and all remaining governance scripts.
- **Unchanged boundaries:** Zero breaking changes to `rule-gen/v1`, `plugin-gen/v2`, `KebabSlug`, `agent-gen` 12 runtime dependencies, zero Python cross-imports with `artagon-eval-*`, and zero mutations to `AGENTS.md`.

## Success criteria

- `openspec validate --all --strict --json` reports zero errors, zero warnings, and zero `"Archive would refuse"` notices.
- `agent-gen rules compile` is idempotent across `.claude/rules/`, `.agents/rules/`, and `.codex/rules/` while leaving `AGENTS.md` byte-identical.
- `agent-gen rules check authoring/rules/bundle.yaml --policy authoring/rules/policy.yaml --layout workspace --codex-engine --require-codex` exits `0`, and full mapped negative parity + WAL crash-injection + confidential drift redaction tests pass.
- Atomic `2.2.0` release bump lands with `release.yml`'s `verify-codex-rules` job; `make gate REQUIRE_CODEX=1` (with `>= 85%` pure branch coverage) and `nix build .#checks.<system>.offline` exit `0`.
