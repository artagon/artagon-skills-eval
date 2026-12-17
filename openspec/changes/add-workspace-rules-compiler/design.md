# Design: Workspace Rules & Codex ExecPolicy Compiler (`rule-gen/v2`)

## Architectural Summary

`add-workspace-rules-compiler` introduces a declarative `rule-gen/v2` compiler inside `packages/artagon-agent-gen` (`v2.2.0`) while preserving `v2.1` (`rule-gen/v1`, `KebabSlug`, all `v2.1` goldens, and all `31/31` embedded provider schemas) unchanged. All modules strictly obey FCIS layering (`cli -> shell -> ports -> domain -> shims`), `<= 300` physical lines per module, `CC <= 8`, zero `# type: ignore`, zero relative imports in `src/`, and zero `Any` in `domain/`/`ports/`/`shims/`.

### Module Boundaries & Layer Placement

1. **Pure Domain (`packages/artagon-agent-gen/src/artagon_agent_gen/domain/templates/`):**
   - `codex_execpolicy.py` (Task `2.3`, lands before `2.2`): owns `RuleSlug` (`^[a-z][a-z0-9]*(?:[-_][a-z0-9]+)*$`), `CodexDecision`, `CodexPrefixRule` (non-empty `pattern` of tokens/alternative tuples, non-empty `match` and `not_match` argv tuples rendered via `shlex.join`, zero arbitrary Starlark passthrough), `CodexExecPolicyBundle`, and deterministic Starlark rendering.
   - `workspace_rules.py` (Task `2.2`, imports `RuleSlug` & `CodexExecPolicyBundle` from `codex_execpolicy.py`): defines `RuleGlob`, discriminated `ClaudeActivation` (`ClaudeAlways | ClaudePaths | None`), discriminated `AgyActivation` (`AgyAlwaysOn | AgyGlob | AgyModelDecision | AgyManual | None`), `FileBody` (strictly under `bodies/*.md`), `WorkspaceRule`, `WorkspaceRuleBundle` (`schema_version = "rule-gen/v2"`), independent `WorkspaceRulePolicy`, pure Markdown/frontmatter renderers, and pure pre-write validators (prefix-to-scope law, generic `project_tokens` rejection, machine-local path rejection allowing bare prose `file://` tokens, and `<= 24_000` UTF-8 byte Antigravity cap).
   - Zero `yaml`, filesystem, subprocess, or network imports in `domain/`.
2. **Bounded Loader (`shell/loaders/rules.py`):**
   - `_StrictSafeLoader` enforces file-size caps, nesting depth `<= 32`, pre-construction expanded node budget `<= 4096` (blocking alias cycles and Billion-Laughs DAGs), scalar-only keys, and decoded duplicate-key rejection.
   - Confines `bundle.yaml`, `policy.yaml`, and `bodies/*.md` reads via trusted `O_DIRECTORY | O_NOFOLLOW` dirfd acquisition.
3. **Confined Transactional Compiler & Codex Engine (`shell/templates/workspace_rules.py` + split helpers):**
   - Closed 3-directory allowlist: exclusively `.claude/rules/*.md`, `.agents/rules/*.md`, and `.codex/rules/*.rules`. `AGENTS.md`, `packages/AGENTS.md`, `rules/AGENTS.md`, `CLAUDE.md`, and `AGENT.md` are strictly out of bounds.
   - Shallow `fstatat(..., AT_SYMLINK_NOFOLLOW)` inventory fails with `ExitCode.DRIFT = 10` on missing files, content/mode drift, empty subdirs, FIFOs, symlinks, hardlinks (`st_nlink > 1`), or orphan extra files, emitting metadata-only drift diagnostics via shared `domain/config/drift.py` (zero preexisting file bytes on stdout or stderr).
   - **Explicit atomicity boundary:** POSIX `rename()` across 3 directories cannot give lockless cross-directory snapshot isolation to unsynchronized external readers; `compile --layout workspace` provides serialized crash-safe idempotent recovery on a quiesced workspace.
   - **Write-ahead recovery journal protocol:**
     1. Ensure private `0o700` state directory on the same filesystem, acquire exclusive writer `flock`, and unconditionally `fsync(state_dir_parent_fd)` under lock before publishing any journal or mutating destinations.
     2. Stage all rendered files in the private `0o700` staging directory and `fsync` each staged file.
     3. Write `journal.tmp` (intent, target paths, expected post-image SHA-256, and verified preimages with bytes, `st_mode & 0o7777`, `(st_dev, st_ino)`, or `absent: true`) -> `fsync(journal_fd)` -> `rename(journal.tmp, journal)` -> `fsync(state_dir_fd)`.
     4. Immediately before each destination rename, revalidate `(st_dev, st_ino)`, `st_mode & 0o7777`, and preimage SHA-256; rename and `fsync` each target parent directory (plus newly created parent dir entries).
     5. Unlink completed journal -> `fsync(state_dir_fd)` before returning success.
     6. On startup with an unresolved journal, replay rollback idempotently while refusing to clobber intervening edits or mode changes.
   - **Codex engine verification:** Runs ONLY after static AST/schema/inventory checks pass. Copies validated `.rules` bytes into `0o600` files in a `0o700` temp dir (`O_CREAT | O_EXCL | O_NOFOLLOW`), sanitized env, `timeout=30`, `--` argv delimiter, checking individual pattern identity, combined overlapping-prefix decisions, positive `match`, and negative `not_match` vectors.
4. **CLI (`cli/commands/rules.py`, `cli/app.py`):**
   - Lazy subcommand group `rules` (`compile`, `check`, `validate`, `schema`) registered in `RootLazyGroup`, keeping cold-start `sys.modules` clean.
   - `CLI_VERSION` stays `2.1.0` through Tasks `2.4` and `2.5`; atomic `2.2.0` bump lands ONLY in Task `2.6` alongside `.github/workflows/release.yml`'s SHA-256-pinned offline `verify-codex-rules` gate.

## Alternatives Rejected

- **Authoring rules under `configs/rules/`:** Rejected because `artagon_eval_core/cli/overlays.py` recursively loads `<repo>/configs/` as eval overlays.
- **Reusing `KebabSlug` (`rule-gen/v1`) or weakening `bundle.yaml` self-checks:** Rejected because repository native rules use snake/mixed slugs (`py_rule_*`, `ase_rule_*`) and self-declared `bundle.yaml` tokens could be silently cleared without an independent `WorkspaceRulePolicy`.
- **Retiring `scripts/check_repo_rules.py` completely:** Rejected because `--check loc` enforces repository-wide `<= 300` LOC governance independently of native rule schemas.
