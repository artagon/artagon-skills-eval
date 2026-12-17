# workspace-rules-compiler Specification

## Purpose
Declarative `rule-gen/v2` workspace-rules and Codex Starlark `execpolicy` compiler in `packages/artagon-agent-gen` (`v2.2.0`), managing `.claude/rules/*.md`, `.agents/rules/*.md`, and `.codex/rules/*.rules` from `authoring/rules/` with independent anti-self-weakening policy checks, confined transactional WAL recovery, metadata-only drift redaction, and an offline SHA-256-pinned Codex release gate.

## Requirements

### Requirement: Pure `rule-gen/v2` workspace-rule and Codex `execpolicy` domain models
`packages/artagon-agent-gen` SHALL provide pure frozen `rule-gen/v2` domain ADTs (`CodexExecPolicyBundle`, `WorkspaceRuleBundle`, `WorkspaceRulePolicy`) with zero `yaml` or filesystem imports, deterministic `shlex.join` Starlark serialization, and zero breaking changes to `rule-gen/v1`, `KebabSlug`, `v2.1` goldens, or `31/31` provider schemas.

#### Scenario: Pure Starlark and Markdown rendering rejects untagged unions and Starlark injection
- GIVEN valid and malformed `rule-gen/v2` rule bundles and `CodexPrefixRule` payloads in memory
- WHEN pure domain validators and renderers process them
- THEN valid bundles SHALL render deterministic Markdown and `ast.parse`-valid Starlark while empty vectors, untagged activations, or invalid slugs SHALL fail closed.

### Requirement: Independent anti-self-weakening repository rule policy
`WorkspaceRulePolicy` loaded from `--policy` SHALL enforce prefix-to-scope laws, mandatory `project_tokens`, paired target activations, required rule and Codex policy slugs, `24_000`-byte Antigravity limits, and machine-local path bans (while allowing bare prose `file://` tokens), rejecting self-weakening `bundle.yaml` edits with `ExitCode.POLICY` (`3`).

#### Scenario: Weakened `bundle.yaml` with regenerated outputs still fails policy validation
- GIVEN a modified `bundle.yaml` that drops required `project_tokens`, weakens a generic rule scope, or omits required Codex rules alongside regenerated outputs
- WHEN `agent-gen rules check --policy authoring/rules/policy.yaml` runs
- THEN validation SHALL fail closed with `ExitCode.POLICY` (`3`) before any write or pass verdict.

### Requirement: Bounded YAML loader and closed 3-directory dirfd confinement
`shell/loaders/rules.py` SHALL enforce file-size caps, nesting depth `<= 32`, pre-construction node budget `<= 4096`, scalar-only keys, and decoded duplicate-key rejection; `--layout workspace` SHALL manage exclusively `.claude/rules/*.md`, `.agents/rules/*.md`, and `.codex/rules/*.rules` via `O_DIRECTORY | O_NOFOLLOW` dirfds, leaving `AGENTS.md` out of bounds.

#### Scenario: Alias bombs, traversal paths, and `AGENTS.md` targets fail closed
- GIVEN a YAML alias bomb, duplicate-key bundle, symlinked ancestor, or target resolving outside the three allowlisted rule directories
- WHEN the loader or compiler acquires inputs and targets
- THEN execution SHALL fail closed and `AGENTS.md` SHALL remain byte-identical.

### Requirement: Shallow `fstatat` inventory and metadata-only confidential drift redaction
Workspace rule checks SHALL perform shallow descriptor-relative `fstatat` enumeration across all three rule directories and exit `10` (`ExitCode.DRIFT`) on missing files, byte or mode drift, empty subdirectories, FIFOs, symlinks, hardlinks (`st_nlink > 1`), or orphan files without echoing preexisting file bytes on stdout or stderr.

#### Scenario: Confidential preexisting content and unexpected directory entries emit redacted exit `10`
- GIVEN a modified rule file containing a confidential canary string plus an unmanaged orphan file, symlink, FIFO, or empty subdirectory
- WHEN `agent-gen rules check --layout workspace` runs in text and JSON modes
- THEN it SHALL exit `10` with metadata-only drift diagnostics and zero occurrences of the canary on stdout or stderr.

### Requirement: Serialized crash-safe write-ahead journal recovery
`agent-gen rules compile --layout workspace` SHALL serialize writers with an exclusive `flock` inside a private `0o700` same-FS state directory, unconditionally `fsync(state_dir_parent_fd)` under lock, persist a `fsync`-backed write-ahead journal with verified preimages before any rename, revalidate identity/mode/digest before mutation, and recover idempotently after crashes.

#### Scenario: Creator takeover and crashes before or after journal sync barriers recover cleanly
- GIVEN fault injections during first-run state-dir creation, between `mkdir` and parent `fsync`, before and after both `state_dir_fd` sync barriers, and mid-rename
- WHEN a subsequent `compile` invocation runs
- THEN unresolved journals SHALL roll back verified destinations idempotently without clobbering intervening edits or mode changes.

### Requirement: Staged Codex `execpolicy` verification and offline release gate
Codex `execpolicy` verification SHALL run only after static checks pass, staging validated bytes into `0o600` files inside a `0o700` temp directory (`timeout=30`, `--` delimiter) to verify individual patterns, overlapping-prefix decisions, `match`, and `not_match` vectors; `release.yml` SHALL gate `publish` on a SHA-256-pinned offline `verify-codex-rules` job landing with `2.2.0`.

#### Scenario: Static failure short-circuits engine and required missing engine fails closed
- GIVEN a bundle with static errors, an overlapping-prefix Codex rule mismatch, or a missing `codex` binary under `--require-codex`
- WHEN `agent-gen rules check --codex-engine` executes
- THEN static failures SHALL skip subprocess execution, decision mismatches and missing required engines SHALL fail closed, and valid overlapping rules SHALL pass.

### Requirement: Lazy CLI registration, shadow-run parity, and scoped legacy retirement
`agent-gen rules {compile,check,validate,schema}` SHALL register lazily in `RootLazyGroup` preserving cold-start `sys.modules` isolation; cutover SHALL pass a mapped old-vs-new negative parity matrix and retire ONLY `scripts/check_repo_rules.py --check rules` and `scripts/check_codex_rules.py` while permanently retaining `scripts/check_repo_rules.py --check loc`.

#### Scenario: Legacy rule checks retire while `check_repo_rules.py --check loc` and cold-start isolation hold
- GIVEN the post-cutover workspace after Task `2.7` retirement
- WHEN `agent-gen --help`, `agent-gen rules check`, and `python3 scripts/check_repo_rules.py --check loc` execute
- THEN forbidden lazy modules SHALL stay absent on cold start, `scripts/check_codex_rules.py` SHALL be deleted, and `--check loc` SHALL remain active.
