# Python Architecture Rules Index (`artagon-skills-eval`)

All enforceable Python, Shell, configuration, and workspace architecture rules are externalized into native rule files for **Antigravity** (`.agents/rules/`), **Claude Code** (`.claude/rules/`), and **OpenAI Codex** (`AGENTS.md`, `packages/AGENTS.md`, `rules/AGENTS.md`, `rust/AGENTS.md`, `.codex/rules/`), plus mechanical `ast-grep` checks in [`rules/python/`](../rules/python/). All existing ADRs ([`docs/adr/`](adr/)) and all thirteen `import-linter` contracts in [`pyproject.toml`](../pyproject.toml) remain authoritative.

## Native Rule Files

Generic portable rules use language prefixes (`py_rule_*`, `sh_rule_*`); `artagon-skills-eval`-specific rules use the `ase_rule_*` prefix.

| Pillar / Topic | Generic vs Project | Antigravity (`.agents/rules/`) | Claude Code (`.claude/rules/`) |
| --- | --- | --- | --- |
| Pillar 1: Frozen ADTs, immutable collections, PEP 695 typing | Generic | [`py_rule_frozen_adts_and_types.md`](../.agents/rules/py_rule_frozen_adts_and_types.md) | [`py_rule_frozen_adts_and_types.md`](../.claude/rules/py_rule_frozen_adts_and_types.md) |
| Pillar 1.4: Frozen `*Config`/`*Profile`, `*Builder`, zero magic strings | Generic | [`py_rule_config_and_no_magic_strings.md`](../.agents/rules/py_rule_config_and_no_magic_strings.md) | [`py_rule_config_and_no_magic_strings.md`](../.claude/rules/py_rule_config_and_no_magic_strings.md) |
| Pillars 2–3: FCIS, Protocol ports, zero silent failures, Typer+Rich CLI | Generic | [`py_rule_fcis_errors_and_cli.md`](../.agents/rules/py_rule_fcis_errors_and_cli.md) | [`py_rule_fcis_errors_and_cli.md`](../.claude/rules/py_rule_fcis_errors_and_cli.md) |
| Pillar 4: Hypothesis property testing & static quality gates | Generic | [`py_rule_testing_and_quality_gates.md`](../.agents/rules/py_rule_testing_and_quality_gates.md) | [`py_rule_testing_and_quality_gates.md`](../.claude/rules/py_rule_testing_and_quality_gates.md) |
| Shell dialect contracts, style & defensive gating | Generic | [`sh_rule_conventions.md`](../.agents/rules/sh_rule_conventions.md) | [`sh_rule_conventions.md`](../.claude/rules/sh_rule_conventions.md) |
| Workspace typestates, `HarnessProfile`, prior-art pins & ADR-0012 shims | Project (`ase_rule_`) | [`ase_rule_domain_contracts_and_shims.md`](../.agents/rules/ase_rule_domain_contracts_and_shims.md) | [`ase_rule_domain_contracts_and_shims.md`](../.claude/rules/ase_rule_domain_contracts_and_shims.md) |
| Security, confinement & subscription-only invariants | Project (`ase_rule_`) | [`ase_rule_security_and_subscription.md`](../.agents/rules/ase_rule_security_and_subscription.md) | [`ase_rule_security_and_subscription.md`](../.claude/rules/ase_rule_security_and_subscription.md) |
| OpenSpec `2.4.0`, documentation ownership & `ast-grep` CLI policy | Project (`ase_rule_`) | [`ase_rule_workspace_openspec_and_docs.md`](../.agents/rules/ase_rule_workspace_openspec_and_docs.md) | [`ase_rule_workspace_openspec_and_docs.md`](../.claude/rules/ase_rule_workspace_openspec_and_docs.md) |

Codex native layering:

- Hierarchical instructions & `## Code Review Rules`: [`AGENTS.md`](../AGENTS.md), [`packages/AGENTS.md`](../packages/AGENTS.md), and [`rules/AGENTS.md`](../rules/AGENTS.md).
- Starlark command execution policies: [`py_rule_uv_packaging.rules`](../.codex/rules/py_rule_uv_packaging.rules) and [`ase_rule_exec_policy.rules`](../.codex/rules/ase_rule_exec_policy.rules).

## Mechanical Enforcement Summary

Configured in [`pyproject.toml`](../pyproject.toml), [`sgconfig.yml`](../sgconfig.yml), and root [`Makefile`](../Makefile) (`make help` lists all targets):

| Gate | Workspace Requirement | Command |
| --- | --- | --- |
| **Ruff** | `E, F, I, B, UP, SIM, RUF, C90, PT, RET, ARG, BLE, TRY, T20, S` (`ignore = ["E501"]`), McCabe `max-complexity = 8`. | `make lint fmt-check` |
| **Radon & LOC** | Zero Grade-C+ functions (`CC > 10`) and `<= 300` lines across `src`, `packages/*/src`, and `scripts/check_*.py`. | `make complexity loc-check` |
| **mypy & basedpyright** | Dual strict mode (`pydantic.mypy`, `exhaustive-match`, `reportAny`/`reportUnusedCallResult = "error"`, zero `# type: ignore` in `src/`). | `make typecheck` |
| **Architecture & AST** | All 13 `import-linter` contracts + `boundary_check` and all 19 `ast-grep` rules (`5` baseline + `11` generic `py_rule_*` + `3` project `ase_rule_*`). | `make arch` |
| **Native Rules & Policies** | Claude/Agy schema & body parity, Codex `AGENTS.md` chain `< 32 KiB`, relative links, `ast-grep` IDs, and `.codex/rules/*.rules`. | `make rules-check` |
| **pytest + Hypothesis** | Unit, `@pytest.mark.property` (`dev`/`ci`/`thorough`/`nightly` in [`conftest.py`](../conftest.py)), hot-path, and negative typing suites (`--fail-on-skip`). | `make test-prop && make test` |

## Cross-Repository Reference Mapping

When porting patterns between `artagon-scripts` (`tools/agent-gen/`) and `artagon-skills-eval`, map constructs 1-to-1:

| Concept | `artagon-scripts` (`tools/agent-gen/`) | `artagon-skills-eval` |
| --- | --- | --- |
| Frozen model base | `AgentModel` (`frozen=True, extra="forbid"`) | `FrozenModel` (`+ strict=True, validate_default=True, _evolve()`) |
| Immutable mapping | `FrozenMap[K, V]` (`MappingProxyType` + `deep_freeze`/`deep_thaw`) | `PersistentMap[K, V]` (`rpds.HashTrieMap`) |
| Fallible returns | Typed `AgentGenError` subclass -> CLI boundary `typer.Exit` | `EvalResult[T] = Result[T, EvalError]` -> `emit_cli_result` -> `typer.Exit` |
| Generic interfaces | `class TargetCompiler[MetaT: AgentModel](Protocol)` | Typed Effect `Protocol` ports (`artagon_eval_core.ports`) + Pluggy hookspecs |
| Internal envelopes | `@dataclass(frozen=True, slots=True)` (`CompileContext`, `CompileResult`, `GeneratedArtifact`) | `@dataclass(frozen=True, slots=True)` (`AppContext`) |
| Complexity budget | Ruff `C90` `<= 10`, `radon cc -n C` empty | Ruff `C90` `<= 8`, `radon cc -n C` empty |
