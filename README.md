# Artagon Skills Eval

[![CI](https://github.com/artagon/artagon-skills-eval/actions/workflows/ci.yml/badge.svg)](https://github.com/artagon/artagon-skills-eval/actions/workflows/ci.yml)
[![Release](https://img.shields.io/badge/release-v0.2.0-blue)](https://github.com/artagon/artagon-skills-eval/releases/tag/v0.2.0)
![Python](https://img.shields.io/badge/python-3.12%20%7C%203.13-blue)
![License](https://img.shields.io/badge/license-MIT-green)
![Nix](https://img.shields.io/badge/nix-nixos--26.05-blue)
![OpenSpec](https://img.shields.io/badge/OpenSpec-2.4.0-blue)

Evaluate Agent Skills and compare CLI harness campaigns across Claude, Codex, Copilot, and Antigravity. The workspace provides skill linting, evaluation workflows, campaign tooling, trace analysis, and optional adapters. See [ABOUT.md](ABOUT.md) for architecture and design guarantees.

[Installation](#end-user-installation) · [Quick start](#quick-start) · [CLI reference](#cli-reference) · [Configuration](#configuration) · [Plugins and APM](#standalone-multi-cli-plugin--apm-installation) · [Verification](#verification)

## End-User Installation

Install the CLI tools with Python 3.12 or 3.13 and `uv`:

```bash
uv tool install artagon-skills-eval
```

Install optional integrations with the tool, or into an existing Python environment:

```bash
uv tool install 'artagon-skills-eval[waza,skillspec,dspy,skillopt,evoskill,phoenix,mlflow]'
uv pip install 'artagon-skills-eval[waza,skillspec,dspy,skillopt,evoskill,phoenix,mlflow]'
uv tool install 'artagon-skills-eval[all-adapters]'
uv tool install 'artagon-skills-eval[agent-gen]'
uv pip install 'artagon-skills-eval[mlflow-skinny]'
```

The `evoskill` extra is pinned to the upstream `2.0.0` source archive at a reviewed commit and SHA-256 in the workspace lock. Install it through this project's uv workspace so the source pin is applied.

From a checkout, run the locked workspace or use the Nix flake:

```bash
uv sync --frozen
uv run --frozen harness-eval version
uv run --frozen skill-eval version
uv run --frozen agent-gen --version
nix run . -- --help
nix run .#skill-lint -- --help
nix run .#agent-gen -- --help
nix build .#agent-gen-hooks
nix develop .#dev
nix develop .#skillopt
```

## Quick start

For an initial check of a target repository, select its root and skills directory:

```bash
skill-lint --repo-root . --skills-dir skills
harness-eval --repo-root . auth status
harness-eval adapters
```

Skill evaluation is subscription-only. General harness campaigns default to subscriptions. API-key use requires explicit authorization and a finite budget. Use command help for required inputs and options before running a campaign.

## CLI reference

### `harness-eval`

Global options include `--output`, `--repo-root`, `--config-dir`, `--skills-dir`, `--work-dir`, `--cli-overlay`, and `--operator-cache`. Place these before the command. Run `harness-eval COMMAND --help` for command-specific arguments.

| Command | Purpose |
| --- | --- |
| `version`, `adapters` | Show the installed version or discover optional adapters. |
| `auth` | Check billing policy and optionally verify isolated credentials; its default action is `status`. |
| `preflight`, `probe`, `freeze` | Check protocol readiness, probe CLI capabilities, and resolve and hash a draft protocol. |
| `run`, `status`, `analyze` | Dispatch or preview a campaign, read progress, and analyze paired results. |
| `trace-query`, `trace-export` | Query traces through a read-only database or export redacted traces. |
| `waza-import`, `waza-export` | Import Waza suites or export traces through the configured service. |
| `optimize-gepa` | Route guarded optimization to an installed adapter. |
| `nix-check`, `nix-shell` | Run the offline selfcheck or return an isolated Nix invocation. |
| `schema export` | Export packaged canonical schemas. |

### `skill-eval`

Run `skill-eval COMMAND --help` for the required paths and options.

| Command | Purpose |
| --- | --- |
| `version` | Show the installed version. |
| `lanes-build`, `lanes-run`, `lanes-score` | Build a train and validation plan, run it with a subscription runner, and merge scores. |
| `gate`, `promote` | Evaluate paired holdout cases or verify an outcome, then stage a patch from an accepted signed outcome. |
| `generate`, `validate-results`, `lint` | Generate suites or check drift, validate results, and lint skills. |
| `report`, `purge` | Render a redacted campaign report or remove a confined run directory. |
| `ntm-lab` | Analyze paired NTM lab evidence and lane health; requires `--experiment`. |

### `agent-gen` and Rust hook runtime

`artagon-agent-gen` ([packages/artagon-agent-gen](packages/artagon-agent-gen/README.md)) compiles multi-harness agent, skill, hook, plugin, NTM, CAO, and MCP specifications (`agent-gen/v2`) and pairs with the isolated Rust hook-policy runtime under [rust/agent-gen-hooks-rs](rust/agent-gen-hooks-rs/Cargo.toml) (`agent-gen-hooks` and `agent-gen-hook-dispatch`).

| Command | Purpose |
| --- | --- |
| `compile`, `check`, `validate`, `inspect` | Compile specs atomically, detect metadata-only drift (`exit 10`), validate schemas, and inspect bundles. |
| `targets`, `schema` | Inspect the 15-harness capability registry and export Draft 2020-12 JSON Schemas. |
| `mcp`, `skills`, `hooks`, `plugins` | Manage multi-provider MCP configs, portable skills/APM archives, operator-trusted hooks, and 8-manifest plugins. |
| `lint` | Run AST-based Markdown, link, security, and `31/31` provider-schema linting (`text`, `json`, `sarif`). |

### Other entry points

`skill-lint` validates skills selected by `--skills-dir`, `--plugin-dir`, or `--all-plugins`. Use `--repo-root` to select the repository. `skill-eval lint` uses the same linter.

`skillopt-runner status` checks whether the optional SkillOpt adapter is installed. `skillopt-runner dry-run` runs its allowlisted mock-only smoke. `harness-eval-nix-check check` validates the locked Nix receipt and accepts `--repo-root` and `--offline`.

## Configuration

Harness configuration resources resolve in this order, from lowest to highest precedence:

1. Packaged Defaults.
2. Target Repo Overlays selected by `--repo-root` or `--config-dir`.
3. Explicit CLI Flags, including `--cli-overlay`.
4. Operator Local Model Caches supplied through `--operator-cache`.

Later resource layers replace the entire value for the same resource key. Invalid target configuration fails closed. `--skills-dir` and `--work-dir` select the target skills and isolated work directories. Consult each command's help for its supported options.

## Standalone Multi-CLI Plugin & APM Installation

Choose the installation method for your host. All methods use the portable operator skills in [skills/](skills/). The APM package excludes the project-local engineering skills under `.agents/skills/`.

- **Claude Code.** Run `claude plugin marketplace add artagon/artagon-skills-eval` and then `claude plugin install artagon-skills-eval@artagon-skills-eval`. [Marketplace](.claude-plugin/marketplace.json) · [Plugin](.claude-plugin/plugin.json) · [Claude Code CLI reference](https://code.claude.com/docs/en/plugins/cli-reference)
- **Codex.** Run `codex plugin marketplace add artagon/artagon-skills-eval`, then `codex plugin add artagon-skills-eval@artagon-skills-eval`. [Marketplace](.agents/plugins/marketplace.json) · [Plugin](.codex-plugin/plugin.json) · [Codex marketplace metadata](https://developers.openai.com/plugins/build/plugins#marketplace-metadata)
- **GitHub Copilot CLI.** Run `copilot plugin install artagon/artagon-skills-eval`. [Plugin](.copilot-plugin/plugin.json) · [Copilot CLI plugin reference](https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-plugin-reference)
- **Antigravity.** From the repository root, run `agy plugin validate .` and `agy plugin install .`. [Plugin](plugin.json) · [Operator guide](EXTENSION.md) · [Antigravity plugin documentation](https://antigravity.google/docs/build-plugins)
- **APM.** From a consumer project, run `apm install artagon/artagon-skills-eval`. [Manifest](apm.yml) · [Lockfile](apm.lock.yaml) · [APM install reference](https://microsoft.github.io/apm/reference/cli/install/)

Optional Python integrations are discovered lazily. Install the needed extras and use `harness-eval adapters` to inspect discovery. A missing adapter reports an unavailable error.

Trace export commands that sign evidence accept `--hmac-key-file`. The file must be a regular file with mode `0600` and contain a 64-character hexadecimal encoding of 32 bytes. Keep it outside source control.

EvoSkill reports `os_sandbox_active=True` only when candidates run inside the OS sandbox, which denies network access and projects no ambient OAuth credentials. Hosted inference is therefore unavailable inside that boundary. The explicit `--allow-unsandboxed-candidates` fallback uses the catalog's `reflect_no_tools` profile, rejects tool use, and records the integrity downgrade. A brokered inference path is deferred until after `v0.2.0`.

## Verification

From a checkout with the development dependencies installed, use the root [Makefile](Makefile) (`make help` lists all targets):

```bash
make check-fast      # ruff lint/format, exit-safe radon, 300-LOC, ast-grep, native agent rules
make check-diff      # fast checks scoped to git-changed files
make rules-check     # validate Claude/Agy/Codex native rules, links, and policy files
make check           # full static, architecture, OpenSpec, skills, and Nix offline checks
make rust-check      # cargo fmt, clippy -D warnings, and offline 4-graph cargo-deny
make rust-test       # locked Rust workspace, client-http, and otlp feature tests
make agent-gen-test  # agent-gen tests + fresh-JSON >= 85% pure branch coverage check
make security        # Bandit static security scan on packages/artagon-agent-gen/src
make gate            # full polyglot pre-PR parity gate (Python + Rust + coverage, --fail-on-skip)
```

Use `make nix-check` (`harness-eval-nix-check --offline`) for the offline Nix selfcheck. See [CONTRIBUTING.md](CONTRIBUTING.md) for contributor guidance.

## Project information

[Security](SECURITY.md) · [Code of conduct](CODE_OF_CONDUCT.md) · [Changelog](CHANGELOG.md) · [Support](SUPPORT.md) · [License](LICENSE) · [Notice](NOTICE)
