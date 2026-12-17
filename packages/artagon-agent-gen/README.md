# `artagon-agent-gen` (v2.1.0)

Pydantic v2 + Python `>=3.12` Functional Core, Imperative Shell (FCIS) compiler and reusable domain library for multi-harness coding-agent definitions, portable Agent Skills (`agentskills.io` + APM), hooks, commands, rules, plugin manifests & marketplaces, NTM personas, CAO v2.5.4 profiles, and additive MCP configuration sync.

## Architecture & FCIS Layers

`artagon_agent_gen` enforces five inward dependency layers statically via `import-linter` (`5/5` contracts) and `ast-grep`:

```text
cli/  -->  shell/  -->  ports/  -->  domain/  -->  shims/
```

- **`shims/`**: 100% pure stdlib helpers (no third-party deps, no I/O): `SafeRelPath` validation, NFC/casefold APFS collision keys, segment-aware POSIX globs identical on Python 3.12/3.13, strict unique-key JSON parser, and NTM protocol constants.
- **`domain/`**: Pure frozen Pydantic v2 ADTs (`FrozenBase`, `FrozenModel`, `rpds-py` `PersistentMap`/`PersistentSet`, required discriminated union `kind`/`transport` tags, `_reject_bool` guards, schema-walking zero-leak `public_validation_errors`), single-source-of-truth `HARNESS_REGISTRY` (`15` `HarnessProfile` entries), `ConfigPlan` / redacted `DriftReport`, unified `McpServerSpec`, `HookRule` trust projector, `AgentBundle` (`agent-gen/v2`), `domain/skills/` (3-tier NFKC/ASCII/upload `agentskills.io` names, 6-key frontmatter + Claude/Copilot/Kimi extensions, `OpenAiSkillSidecar`, Glassworm/secret compliance scanner across `4` profiles, `ApmManifest`/`ApmLockfile`/`ApmExportsManifest`), and `domain/templates/` (`CommandTemplate`, `RuleTemplate` with Antigravity `24,000`-byte cap, 8-format `PluginManifestSpec`, `MarketplaceSpec`, `PluginBundle` `plugin-gen/v2`).
- **`ports/`**: Pure PEP 695 `Protocol` contracts (`FilesystemPort`, `EnvPort`, `GitPort`, `TemplatePort`, `ArtifactEmitter`, `ConfigMergeEmitter`).
- **`shell/`**: Composition root (`shell/bootstrap.py`), single-pinned `dir_fd` confined filesystem adapter with CAS and `<= 0o600` clamping (`shell/fs.py`), `ImmutableSandboxedEnvironment` Jinja2 adapter, single-read `compile()`/`exec()` Python DSL loader, `tomlkit` AST `OwnedTomlTables` merger, `11` agent emitters (`9` default + `2` extended), `12` standalone MCP emitters (`6` default + `6` extended), `shell/skills/` (confined directory validator, emitters, APM emitters, bomb-/slip-proof stdlib `.zip`/`.tar.gz` packer/unpacker), `shell/hooks/` (`6` trust-gated hook emitters), and `shell/templates/` (command, rule, 8-manifest plugin, and marketplace emitters).
- **`cli/`**: Hardened `LazyTyperGroup` root CLI (`pretty_exceptions_enable=False`, `pretty_exceptions_show_locals=False`, `rich_markup_mode=None`) with cold-start import isolation across all `10` top-level commands, raw ANSI-free JSON stdout, escaped Rich stderr, and stderr-only `structlog`.

### Supported Targets & Extended Harnesses

- **11 agent compilation emitters** (`agent-gen targets`):
  - **9 default active targets**: `claude`, `codex`, `copilot`, `antigravity` (`agy`), `kimi`, `opencode`, `gemini`, `ntm`, `cao`.
  - **2 extended targets** (`-t cursor,antigravity_ide` / `agy-ide`): `cursor` (`.cursor/agents/<slug>.md`) and `antigravity_ide` (`agents/<slug>.md`).
- **12 standalone MCP sync providers**:
  - **6 default active providers**: `claude`, `codex`, `copilot`, `antigravity` (`agy`), `kimi`, `grok` (`grok-build`).
  - **6 extended providers** (`--provider ...`): `gemini`, `cursor`, `windsurf` (user-scope only, `<= 100` tools), `qwen`, `opencode` (refuses `.jsonc` with `ExitCode.IO_CONFIG = 5`), `antigravity_ide` (`agy-ide`).
- **6 active standalone hook emitters**: `claude`, `codex`, `copilot`, `antigravity`, `kimi`, `grok` (fail-closed `ExitCode.TRUST_DENIED = 6` without `--allow-bundled-hooks` or pinned SHA-256 allowlist; portable `agent_skills` bundles exit `3`).
- **15 registered `HarnessProfile` entries** (`agent-gen targets --all-harnesses`): includes `agent_skills` portable APM profile.

## Quick Start

```bash
uv sync --group dev
uv run --frozen agent-gen --version
uv run --frozen agent-gen targets --all-harnesses
./packages/artagon-agent-gen/scripts/agent-gen.py validate path/to/agents.yaml
./packages/artagon-agent-gen/scripts/agent-gen.py skills validate path/to/skill-dir --profile portable
```

## Reusable v2.1 Library API

Top-level `artagon_agent_gen` exposes `__version__` (`"2.1.0"`) and lazy PEP 562 imports for `domain` (agents, harnesses, config, MCP, hooks, security, skills/APM, commands/rules/plugins/marketplaces) and `ports` types without loading CLI, YAML, TOML, Jinja2, or Rich eagerly:

```python
from artagon_agent_gen import (
    ApmManifest,
    Capabilities,
    CommandTemplate,
    HARNESS_REGISTRY,
    HarnessId,
    MarketplaceSpec,
    PluginBundle,
    PluginManifestSpec,
    ReadOnlyPolicy,
    RuleTemplate,
    SkillBundle,
    SkillComplianceProfile,
    SkillFrontmatterSpec,
    SkillTemplate,
    agent,
    agent_bundle,
    evaluate_skill_compliance,
    get_harness_profile,
)
from artagon_agent_gen.shell.targets.compiler import compile_bundle

claude_profile = get_harness_profile("claude")
assert claude_profile is HARNESS_REGISTRY[HarnessId.CLAUDE]

spec = (
    agent("kb-researcher", "Read-only local Markdown researcher returning cited answers.")
    .with_policy(ReadOnlyPolicy(kind="read_only", allow_read_only_shell=True))
    .with_capabilities(
        Capabilities.read_only_fs()
        | Capabilities.shell_ro("qmd")
        | Capabilities.mcp("qmd", "query", "get", "status", access="read")
    )
    .with_skills("qmd-search")
    .with_template("# {{ agent.slug }}\n\nUse {{ mcp_tool('qmd', 'query') }}.\n")
    .with_targets(HarnessId.CLAUDE, HarnessId.ANTIGRAVITY, HarnessId.COPILOT, HarnessId.CODEX)
)
result = compile_bundle(agent_bundle("kb-plugin", spec))
```

## Authoring Modes (`agent-gen/v2`, `skill-gen/v1`, `plugin-gen/v2`)

### 1. Declarative YAML (`agents.yaml`)

All discriminated unions require explicit `kind:` (or `transport:`) tags with zero implicit defaults:

```yaml
schema_version: agent-gen/v2
name: kb-plugin
agents:
  - slug: kb-researcher
    description: Read-only local Markdown researcher returning cited answers.
    policy:
      kind: read_only
      allow_read_only_shell: true
    capabilities:
      - kind: file_read
      - kind: file_search
      - kind: file_glob
      - kind: mcp_tool
        server: qmd
        tool_or_glob: query
        access: read
    targets: [claude, antigravity, copilot, codex]
    overrides:
      codex:
        scope: plugin_staged
        permissions:
          kind: sandbox
          sandbox_mode: read-only
    body:
      kind: template
      template: |
        # {{ agent.slug }}

        Use {{ mcp_tool("qmd", "query") }} to search notes without editing files.
```

### 2. Markdown + Frontmatter Template (`kb-researcher.agent-template.md`)

```markdown
---
slug: kb-researcher
description: Read-only local Markdown researcher returning cited answers.
policy:
  kind: read_only
capabilities:
  - kind: file_read
  - kind: mcp_tool
    server: qmd
    tool_or_glob: query
    access: read
targets: [claude, antigravity, copilot, codex]
---

# {{ agent.slug }}

Use {{ mcp_tool("qmd", "query") }} and cite line numbers.
```

### 3. Confined Python DSL (`spec.py:build_bundle`)

Python DSL specs execute arbitrary Python code and fail closed (`ExitCode.TRUST_DENIED = 6`) unless explicitly authorized on the CLI with `--allow-python-dsl`. Source bytes are read once through a `dir_fd`-confined non-symlink regular file (`st_nlink == 1`, owner/mode checked) and compiled via `compile()`/`exec()` without `.pyc` loading.

```bash
agent-gen --allow-python-dsl validate spec.py:build_bundle --format json
```

## CLI Reference & Trust Flags

Root flags (fail-closed defaults):

- `-V`, `--version`: Print version (`agent-gen 2.1.0`) and exit `0` without importing heavy modules.
- `--allow-python-dsl`: Authorize loading confined `.py[:fn]` DSL specs.
- `--allow-bundled-hooks`: Authorize emitting executable hook rules.
- `--allow-project-stdio-mcp`: Authorize emitting project-scope `stdio` MCP server commands.

Top-level commands (all 10 lazily wired in `RootLazyGroup`; accept `--format text|json` / `-f`):

| Command | Purpose |
| --- | --- |
| `agent-gen compile <spec> -o <dir> [-t ...] [--sync-manifests] [--strict-projections]` | Compile a v2 agent spec (9 default + `cursor`/`antigravity_ide` via `-t`) and atomically write artifacts via `ConfinedRoot` + CAS. |
| `agent-gen check <spec> -o <dir> [-t ...] [--sync-manifests] [--strict-projections]` | Strictly read-only drift check against disk (exits `10` on drift). |
| `agent-gen validate <spec> [-t ...] [--strict-projections]` | Validate schema, policies, templates, and in-memory compilation. |
| `agent-gen inspect <spec> [-t ...]` | Show agents, access policies, projected tools per target, and planned artifacts. |
| `agent-gen targets [--all-harnesses]` | Display the 9 default active agent targets (plus extended agent/MCP emitter summary) or all 15 registered `HarnessProfile` entries with agent/MCP/hook/skill matrix. |
| `agent-gen schema [--scope bundle\|agent\|harnesses] [-o schema.json]` | Export deterministic Draft 2020-12 JSON Schema. |
| `agent-gen mcp sync [--spec <bundle>\|--policy <p> --servers <s>] [--global\|--project <dir>] [-o <dir>] [--provider ...] [--preset ...] [--shared-permissions] [--trust-policy] [--dry-run] [--force]` | Synchronize MCP servers and permissions across 6 default + 6 extended providers (`gemini`, `cursor`, `windsurf`, `qwen`, `opencode`, `antigravity_ide`). |
| `agent-gen mcp init [--global\|--project <dir>] [-o <dir>] [--preset ...] [--detect] [--force] [--dry-run]` | Scaffold a validated global or project MCP policy file (`RefuseOverwrite` without `--force`). |
| `agent-gen mcp check [--spec <bundle>\|--policy <p> --servers <s>] [--global\|--project <dir>] [-o <dir>] [--provider ...] [--ci] [--trust-policy] [--shared-permissions]` | Read-only check for policy errors, home-path leaks (exit `3`), and drift (exit `10`). |
| `agent-gen mcp print-permissions [--spec <bundle>\|--policy <p>] [--provider ...] [--preset ...] [--trust-policy]` | Print resolved permission rules and provider permission snippets (active and extended providers). |
| `agent-gen mcp schema [--scope bundle\|policy\|tool-groups] [-o schema.json]` | Export Draft 2020-12 JSON Schema for MCP bundle, policy, or tool-groups catalog. |
| `agent-gen skills {validate,compile,check,inspect,pack,schema}` | Validate on-disk skill dirs (`spec`/`portable`/`upload`/`artagon`, Glassworm/secret scan), compile `SKILL.md` + `agents/openai.yaml` + APM artifacts, drift-check, pack deterministic `.zip`/`.tar.gz`, and export schemas. |
| `agent-gen hooks {compile,check,validate,schema}` | Compile, drift-check, validate, and export Draft 2020-12 schemas for trust-gated multi-harness hook bundles (`claude`, `codex`, `copilot`, `antigravity`, `kimi`, `grok`). |
| `agent-gen plugins {compile,check,validate,schema}` | Compile, drift-check, validate, and export schemas for `plugin-gen/v2` bundles (8 plugin manifests, commands, rules, marketplaces, and trust-gated hooks). |

## Provider Schema Validation (`31/31` Vendored Coverage)

`packages/artagon-agent-gen/src/artagon_agent_gen/data/schemas/providers/` vendors all `31` verbatim Draft 2020-12 provider schemas (verified offline with `PROVENANCE.json` SHA-256 digests and local `$ref` resolution):

- **26 root schemas** validated directly against actual emitted `v2.1.0` bytes across agents, MCP configs, Kimi permission rules, `SKILL.md` frontmatter, `agents/openai.yaml` sidecars, commands, hooks, and Claude/Copilot/Codex plugin manifests.
- **5 Antigravity `$ref` helper sub-schemas** (`capabilities-config`, `mcp-http-server`, `mcp-stdio-server`, `subagent-capabilities`, `system-instruction-section`) bound and verified via `PROVENANCE.json` `local_refs`.

## Unified Exit Codes (`ExitCode(IntEnum)`)

All agent, `mcp`, `skills`, `hooks`, and `plugins` subcommands share one unified exit-code table separating drift (`10`) from crashes (`70`):

| Code | Name | Meaning |
| --- | --- | --- |
| `0` | `OK` | Clean execution / zero drift. |
| `2` | `VALIDATION` | Schema, YAML/JSON/TOML parse, unknown target/option, skill compliance error, or template render error. |
| `3` | `POLICY` | Access policy violation, strict projection failure, home-path leak, Windsurf project/tool-cap violation, portable-bundle hooks, `fail_closed` on fail-open runtime, or archive policy violation. |
| `4` | `PATH_SAFETY` | Symlink, FIFO, hardlink, `EISDIR`/`ENOTDIR`/`ELOOP`/`EXDEV`, path escape, archive slip, or APFS/NFC collision. |
| `5` | `IO_CONFIG` | Missing input file, malformed TOML ownership, OpenCode `.jsonc` merge refusal, CAS conflict, overwrite without `--force`, or OS I/O error. |
| `6` | `TRUST_DENIED` | Untrusted Python DSL, bundled hooks, or project-scope `stdio` MCP without explicit operator flag. |
| `10` | `DRIFT` | Artifact, config, or permission drift detected by `check`, `mcp check`, `skills check`, `hooks check`, or `plugins check`. |
| `70` | `INTERNAL_ERROR` | Unexpected internal exception (`EX_SOFTWARE`), with zero local variables leaked. |
| `130` | `INTERRUPTED` | Process interrupted (`KeyboardInterrupt` / `SIGINT`). |

## Tier-2+3 Quality Gates

Run from the workspace root:

```bash
uv run --frozen ruff check packages/artagon-agent-gen
uv run --frozen ruff format --check packages/artagon-agent-gen
uv run --frozen mypy
uv run --frozen basedpyright
uv run --frozen radon cc -n C packages/artagon-agent-gen/src
uv run --frozen bandit -r packages/artagon-agent-gen/src -ll -q
uv run --frozen lint-imports
uv run --frozen pytest packages/artagon-agent-gen/tests -m "not typing and not rust_e2e" --fail-on-skip -q
PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 uv run --frozen pytest \
  -p pytest_cov.plugin -p _hypothesis_pytestplugin \
  --import-mode=importlib --fail-on-skip -m typing -q
```
