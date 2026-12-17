# Agent Instructions (`artagon-skills-eval`)

## Project Shape & Workspace Topology

`artagon-skills-eval` is a standalone Python `3.12+` / `3.13` `uv` workspace and Nix flake (`nixos-26.05`) for subscription-first multi-CLI skill and harness evaluation across Claude, Codex, Antigravity, and Copilot. See [README.md](README.md) for operator quickstarts, [ABOUT.md](ABOUT.md) for executive architecture, and [docs/PROVENANCE.md](docs/PROVENANCE.md) for lineage.

| Path | Ownership & Role |
| --- | --- |
| [pyproject.toml](pyproject.toml) & [conftest.py](conftest.py) | `[tool.uv.workspace]` root (`members = ["packages/*"]`), umbrella package `artagon-skills-eval`, root `--fail-on-skip` + Hypothesis profiles, and static/test gate config (13 `import-linter` contracts). |
| [packages/artagon-agent-gen](packages/artagon-agent-gen) | Decoupled Tier-2+3 multi-harness agent, skill, hook, plugin, MCP, and AST lint compiler (`agent-gen` CLI, `31/31` embedded provider schemas, zero cross-imports with `artagon-eval-*`). |
| [rust/agent-gen-hooks-rs](rust/agent-gen-hooks-rs/Cargo.toml) & [rust/AGENTS.md](rust/AGENTS.md) | Isolated Rust Edition 2024 Cargo workspace (`hook-policy`, `hook-ipc`, `hook-server`, MSRV `1.89`, `unsafe_code = "forbid"`) producing `agent-gen-hooks` and `agent-gen-hook-dispatch`. |
| [packages/artagon-eval-core](packages/artagon-eval-core) | Pure FCIS `domain/` models, `Expression` FP primitives, typed Effect `ports/`, `runtime/` (`structlog` + `SecretVault`), `Pluggy` hookspecs, DuckDB/Parquet `store/`, ADR-0012 `-P -s -m` hot-path `shims/`, canonical `data/` schemas/catalogs, and `harness-eval` CLI. |
| [packages/artagon-eval-skills](packages/artagon-eval-skills) | `agentskills.io` `skills-ref` Tier-0/1/2 linter (`spec_adapter.py`), `eval-v2` contracts, generator, lanes/gate/promote workflows, and `skill-eval` / `skill-lint` CLIs. |
| `packages/artagon-eval-{waza,dspy,skillopt,evoskill,skillspec,observability}` | Six decoupled, lazily-loaded `Pluggy` adapters (`importlib.metadata` entry points). Zero cross-adapter imports; missing adapters fail closed with `exit 69`. |
| [flake.nix](flake.nix) | Root Nix flake (`nixos-26.05`) with ADR-0006 `lib.fileset` clean-source filter, eval-time forbidden-file guard, `devShells`, and offline checks. |
| [Makefile](Makefile), [make/targets.yaml](make/targets.yaml) & `scripts/` | Agent- and workflow-optimized GNU Make 3.81+/4.x entrypoints with externalized skill-like target help (`make help`, `make help-<target>`, `make help FORMAT=json`) and repo rule/LOC/diff validators. |
| [sgconfig.yml](sgconfig.yml) & [rules/python](rules/python) | Structural `ast-grep` lint rules (`py_rule_*` generic + `ase_rule_*` project + 5 baseline rules) and `rule-tests/` snapshots. |
| [openspec](openspec/project.md) | OpenSpec `2.4.0` (`spec-driven-evidence` schema), promoted specs (`openspec/specs/`), and active changes (`openspec/changes/`). |
| [skills](skills) & [apm.yml](apm.yml) | Exported portable evaluation Agent Skills (`harness-eval`, `harness-eval-author`, `harness-eval-trace`). |
| `.agents/rules/`, `.claude/rules/`, `.codex/rules/` | Externalized native rule files for Antigravity (`trigger:`/`globs:`), Claude Code (`paths:`), and Codex (hierarchical `AGENTS.md` + Starlark `prefix_rule`). |
| `.agents/skills/` & `.claude/skills` | Project-local Python (`18`), Shell (`8`), Core DSPy/GEPA (`8`), `ast-grep` CLI (`4`), and `ntm-swarm` (`1`) skills via `.claude/skills -> ../.agents/skills` (notices in [.agents/THIRD_PARTY_NOTICES-artagon-python.md](.agents/THIRD_PARTY_NOTICES-artagon-python.md) and [.agents/THIRD_PARTY_NOTICES-artagon-dspy.md](.agents/THIRD_PARTY_NOTICES-artagon-dspy.md)). Excluded from the ADR-0006 Nix allowlist. |

## First Checks

- Run `git status --short --branch` before editing; preserve unrelated local changes.
- Run `openspec list` before planning or implementing behavior changes; follow [`ase_rule_workspace_openspec_and_docs.md`](.agents/rules/ase_rule_workspace_openspec_and_docs.md).
- Follow [`ase_rule_security_and_subscription.md`](.agents/rules/ase_rule_security_and_subscription.md) on every edit and command (zero secret exposure, zero weakened billing/holdout/`O_NOFOLLOW` guards, zero machine-local paths or `file://` URIs).
- Run `ast-grep` via the **CLI directly** (`ast-grep run`, `ast-grep scan`, `ast-grep test` with [sgconfig.yml](sgconfig.yml)); never register or use an `ast-grep` MCP server.

## Externalized Native Rules

Detailed coding, architecture, configuration, security, shell, and workflow rules live in native per-CLI rule files instead of inline prose (see [docs/python-architecture-rules.md](docs/python-architecture-rules.md) for cross-repo mapping). Generic rules use language prefixes (`py_rule_*`, `sh_rule_*`); project-specific rules use the `ase_rule_*` prefix. Claude Code loads `.claude/rules/*.md` automatically by `paths:`; Antigravity loads `.agents/rules/*.md` automatically by `trigger:`/`globs:`; Codex layers root `AGENTS.md`, [packages/AGENTS.md](packages/AGENTS.md), [rules/AGENTS.md](rules/AGENTS.md), and `.codex/rules/*.rules` (Starlark command execution policy).

| Rule | Scope | Antigravity (`.agents/rules/`) | Claude Code (`.claude/rules/`) |
| --- | --- | --- | --- |
| Frozen ADTs, immutable collections, PEP 695 typing | Generic (`**/*.py`) | [py_rule_frozen_adts_and_types.md](.agents/rules/py_rule_frozen_adts_and_types.md) | [py_rule_frozen_adts_and_types.md](.claude/rules/py_rule_frozen_adts_and_types.md) |
| Frozen `*Config`/`*Profile`, `*Builder`, no magic strings | Generic (`**/*.py`) | [py_rule_config_and_no_magic_strings.md](.agents/rules/py_rule_config_and_no_magic_strings.md) | [py_rule_config_and_no_magic_strings.md](.claude/rules/py_rule_config_and_no_magic_strings.md) |
| FCIS layers, zero silent failures, Typer+Rich CLI | Generic (`**/*.py`) | [py_rule_fcis_errors_and_cli.md](.agents/rules/py_rule_fcis_errors_and_cli.md) | [py_rule_fcis_errors_and_cli.md](.claude/rules/py_rule_fcis_errors_and_cli.md) |
| Hypothesis property testing & static quality gates | Generic (`**/*.py`) | [py_rule_testing_and_quality_gates.md](.agents/rules/py_rule_testing_and_quality_gates.md) | [py_rule_testing_and_quality_gates.md](.claude/rules/py_rule_testing_and_quality_gates.md) |
| Shell dialect contracts, Google style & shell gates | Generic (`**/*.sh`) | [sh_rule_conventions.md](.agents/rules/sh_rule_conventions.md) | [sh_rule_conventions.md](.claude/rules/sh_rule_conventions.md) |
| Workspace typestates, `HarnessProfile`, pins & shims | Project (`packages/*/src/**`) | [ase_rule_domain_contracts_and_shims.md](.agents/rules/ase_rule_domain_contracts_and_shims.md) | [ase_rule_domain_contracts_and_shims.md](.claude/rules/ase_rule_domain_contracts_and_shims.md) |
| Security, confinement & subscription-only invariants | Project (always on) | [ase_rule_security_and_subscription.md](.agents/rules/ase_rule_security_and_subscription.md) | [ase_rule_security_and_subscription.md](.claude/rules/ase_rule_security_and_subscription.md) |
| OpenSpec `2.4.0`, doc ownership & `ast-grep` CLI | Project (specs/docs/rules) | [ase_rule_workspace_openspec_and_docs.md](.agents/rules/ase_rule_workspace_openspec_and_docs.md) | [ase_rule_workspace_openspec_and_docs.md](.claude/rules/ase_rule_workspace_openspec_and_docs.md) |

Codex Starlark execution policy files: [`.codex/rules/py_rule_uv_packaging.rules`](.codex/rules/py_rule_uv_packaging.rules) (generic `uv` enforcement) and [`.codex/rules/ase_rule_exec_policy.rules`](.codex/rules/ase_rule_exec_policy.rules) (destructive command & git guardrails).

## Code Review Rules

### Domain Immutability and No Magic Strings

- Flag mutable domain records, mutable `*Config`/`*Profile` classes, `model_copy(update=...)`, stored `*Builder` fields, or raw `os.environ` reads outside composition roots.
  Safe path: inherit `FrozenModel` / frozen `BaseSettings(frozen=True, extra="forbid")`, stage edits via `*Builder.build()`, and pass frozen config explicitly.
- Flag new hardcoded harness names, dotfiles, telemetry artifact filenames, env var keys, or raw `reason_code="..."` literals outside profile/parser boundaries.
  Safe path: externalize into `HarnessProfile`, `TrialLayoutConfig`, or `ReasonCode` `StrEnum`.

### Security, Holdout Quarantine, and Non-Silent Diagnostics

- Flag any change that weakens metered-billing guards, `TestEvalCase` holdout quarantine, `O_NOFOLLOW` confinement, ADR-0006 `flake.nix` allowlists, or `SecretVault` / `RedactedStr` scrubbing.
  Safe path: keep fail-closed typestates and scrubbed `EvalResult` errors routed through `emit_cli_result(...)`.
- Flag silent `except: pass`, `contextlib.suppress(Exception)`, swallowed subprocess streams, or `# type: ignore` in `src/`.
  Safe path: map exceptions at thin shell edges into `EvalError` with redacted stderr diagnostics.

## Installed Repo Skills Routing

Read the matching `SKILL.md` under `.agents/skills/` before executing a routed task; workspace rules take precedence where stricter than generic examples.

| Domain | Installed Skills (`.agents/skills/<name>/SKILL.md`) |
| --- | --- |
| **Python (`18`, `artagon-python v3.0.0`)** | [py-pydantic-adts](.agents/skills/py-pydantic-adts/SKILL.md), [py-type-design](.agents/skills/py-type-design/SKILL.md), [py-functional-arch](.agents/skills/py-functional-arch/SKILL.md), [py-errors](.agents/skills/py-errors/SKILL.md), [py-cli](.agents/skills/py-cli/SKILL.md), [py-config](.agents/skills/py-config/SKILL.md), [py-security](.agents/skills/py-security/SKILL.md), [py-observability](.agents/skills/py-observability/SKILL.md), [py-concurrency](.agents/skills/py-concurrency/SKILL.md), [py-durable-jobs](.agents/skills/py-durable-jobs/SKILL.md), [py-performance](.agents/skills/py-performance/SKILL.md), [py-fastapi](.agents/skills/py-fastapi/SKILL.md), [py-persistence](.agents/skills/py-persistence/SKILL.md), [py-testing](.agents/skills/py-testing/SKILL.md), [py-packaging-uv](.agents/skills/py-packaging-uv/SKILL.md), [py-quality-gates](.agents/skills/py-quality-gates/SKILL.md), [py-craft-refactor](.agents/skills/py-craft-refactor/SKILL.md), [py-review](.agents/skills/py-review/SKILL.md) |
| **Shell (`8`, `artagon-shell`)** | [shell-authoring](.agents/skills/shell-authoring/SKILL.md), [shell-defensive](.agents/skills/shell-defensive/SKILL.md), [shell-bash](.agents/skills/shell-bash/SKILL.md), [shell-posix](.agents/skills/shell-posix/SKILL.md), [shell-zsh](.agents/skills/shell-zsh/SKILL.md), [shell-linting](.agents/skills/shell-linting/SKILL.md), [shell-testing](.agents/skills/shell-testing/SKILL.md), [shell-gate](.agents/skills/shell-gate/SKILL.md) |
| **DSPy / GEPA (`8`, `dspy>=3.5,<3.6`, `gepa>=0.1.4,<0.2`)** | [dspy-optimize-anything](.agents/skills/dspy-optimize-anything/SKILL.md), [dspy-gepa-reflective](.agents/skills/dspy-gepa-reflective/SKILL.md), [dspy-evaluation-suite](.agents/skills/dspy-evaluation-suite/SKILL.md), [dspy-signature-designer](.agents/skills/dspy-signature-designer/SKILL.md), [dspy-fundamentals](.agents/skills/dspy-fundamentals/SKILL.md), [dspy-custom-module-design](.agents/skills/dspy-custom-module-design/SKILL.md), [dspy-output-refinement-constraints](.agents/skills/dspy-output-refinement-constraints/SKILL.md), [dspy-debugging-observability](.agents/skills/dspy-debugging-observability/SKILL.md) |
| **`ast-grep` CLI (`4`, CLI-only)** | [ast-grep](.agents/skills/ast-grep/SKILL.md), [ast-grep-outline](.agents/skills/ast-grep-outline/SKILL.md), [ast-grep-rules](.agents/skills/ast-grep-rules/SKILL.md), [ast-grep-setup](.agents/skills/ast-grep-setup/SKILL.md) |
| **NTM Swarm (`1`)** | [ntm-swarm](.agents/skills/ntm-swarm/SKILL.md) (front door: `.agents/skills/ntm-swarm/scripts/ntm-swarm.sh`) |

## Verification Commands

Prefer the root [Makefile](Makefile) targets (portable across GNU Make 3.81 and 4.x; run `make help` for the full list):

```bash
make check-fast          # ruff lint/format, exit-safe radon, 300-LOC, ast-grep, native rules
make check-diff          # fast lint/format/ast-grep/Rust/rules scoped to changed files
make rules-check         # Claude/Agy/Codex rule schemas, parity, links, ast-grep & Codex policies
make check               # check-fast + mypy/basedpyright + 13 import contracts + openspec + skills + nix
make rust-check          # cargo fmt, clippy -D warnings, offline 4-graph cargo-deny
make rust-test           # locked Rust workspace + client-http + otlp feature tests
make test-rust-e2e       # release build + prebuilt-only Python-to-Rust E2E tests
make agent-gen-test      # agent-gen tests + fresh-JSON >= 85% pure branch ratio
make security            # Bandit static security audit on packages/artagon-agent-gen/src
make test-prop           # Hypothesis property suite (HYPOTHESIS_PROFILE=ci, --fail-on-skip)
make gate                # full polyglot pre-PR parity gate (refuses FILES=/PYTEST_ARGS= narrowing)
```

For shell scripts and CLI smoke checks:

```bash
bash -n <script.sh> && .agents/skills/shell-gate/scripts/shell-gate.sh <script.sh>
uv run --frozen harness-eval --help && uv run --frozen skill-eval --help && uv run --frozen skill-lint --help && uv run --frozen agent-gen --help
```
