# Setup and configuration

Guide marker: `artagon-ntm/setup/v1`.

## Load and invoke the package

Resolve links from the physical packaged SKILL.md, including when discovery uses
a symlink. Each skill bundles the shared guides in its own `references/`
directory and the helper at `scripts/ntm_config.sh`, next to its SKILL.md.
Do not depend on a source checkout or the caller's working directory.

Use the host's native skill interface after activation. Replace `ntm-swarm`
below with the target NTM skill name (`ntm-setup`, `ntm-doctor`,
`ntm-config`, `ntm-swarm`); never assume identical slash syntax.

| Host | Invocation and discovery contract |
| --- | --- |
| Claude Code | Invoke `/artagon-ntm-swarm:ntm-swarm inspect` after local plugin activation. Confirm the named skill appears in native discovery. |
| Codex CLI | Invoke `$ntm-swarm inspect`, or select `ntm-swarm` in `/skills`, after project `.agents/skills` discovery. |
| Agy | Select the exact `ntm-swarm` entry through the installed host's native skill discovery interface. Verify the loaded file and guide; do not invent a slash alias from Claude syntax. |
| Kimi Code | Discover the exact skill from the project's `.agents/skills` directory, then use the installed host's native skill selection interface. Do not use `--skills-dir` as an additive override: it replaces automatic discovery. Preserve native model settings. |
| Grok Build | Confirm the exact skill in native plugin/skill discovery, then select it using the installed interface. Establish isolated activation before invocation; record and restore any explicitly authorized persistent registration. |

For Agy, Kimi, and Grok, obtain the actual selection syntax from the installed
host before claiming invocation support. A missing entry or unknown interface
is `FAIL/UNSUPPORTED`, with cause; reading Markdown manually or validating a
manifest does not pass native discovery. Do not install globally merely to make
a discovery check pass. Host activation and provider launch are separate tests.

The isolated Agy verification used a new project: launch that test with
`--new-project` plus `--add-dir ABSOLUTE_PROJECT`, where `ABSOLUTE_PROJECT` is
the resolved absolute project directory. Starting from that directory alone
does not establish project activation. Canonical skill-directory links under
`ABSOLUTE_PROJECT/.agents/skills/` work; no flat adapters are needed. Preserve
existing entries and resolve linked guides from the physical packaged skill.
Verify discovery in that new project before testing any named operation.
For normal work, select the intended existing project with the native
`--project` option and verify its workspace binding; do not create a new
project on every operation or assume the default project's roots match cwd.

## Harmless invocation contract

Every skill supports the request `inspect` or `preview`, for example
`ntm-swarm preview a spawn; do not launch providers`. These are skill request words,
not new NTM flags. Load the skill and its linked guide, then report
`skill=<name>`, `guide=<guide marker>`, `mode=inspect|preview`, planned action,
required inputs, and `mutations=none`. Do not spawn, send, interrupt, restart,
kill, install, restore, register hosts, or call a model in this mode. Missing
targets may be reported without prompting or inventing ownership. Restrict
commands to help, capability metadata, explicit scoped status, or the helper's
read-only diagnostics/dry-run against a supplied safe path. Do not inspect
unrelated pane content or provider credential files.

For acceptance, record every packaged skill across each target host. Each cell must
prove the host loaded the named skill and its packaged guide, including their
markers. Record `PASS` or `FAIL/UNSUPPORTED` with sanitized evidence and cause.
Keep dependency checks, manifests, native discovery, helper tests, registration,
readiness, and nonce-bearing live terminal responses as separate results.
Failed lanes require repair and block completion; they cannot be waived by a
passing static check. Invocation tests need no provider launch by this skill.

## Discover the installed contract

NTM remains an external executable. Check `ntm version`, `ntm --help`,
the relevant subcommand's `--help`, and `ntm --robot-capabilities` before using
an operation. Use the workspace's RTK contract: `rtk ntm ...` for ordinary
output and `rtk proxy ntm ...` for exact JSON. Examples here show executable
arguments; apply the host's required command transport without changing them.
Never add an unverified flag to make a workflow appear supported.

The authoring baseline was NTM 1.33.0, commit
`445cb2fc955c44e0f7e2bb02b04dd323251936cb`, inspected on 2026-09-09.
Help was read for spawn, send, wait, respawn, kill, status, config, config path,
plugins, plugins list, doctor, and deps. The guides were rechecked against
NTM 1.36.0, commit `fe4cff595073c10a68e5c190bb59cc030e91cab6`, on 2026-10-26. That
build adds `--robot-dialogs`, `--robot-send` with `--op-id`,
`--robot-send-receipt`, and `--robot-version`. Recheck locally because custom
agent flags depend on the selected configuration.

Check executable presence for `ntm`, `tmux`, `jq`, `claude`, `codex`, `agy`, and
`copilot`, and only for the providers the request names. Role-less and legacy
single-role lifecycle and configuration helpers run on Bash 3.2 with `jq` and
POSIX coreutils; Stage-1 composable personas (`#REF+REF`, qualified roots,
`--lanes-file`, `--show-personas`, and content-addressed persona snapshots) use
`python3` (>= 3.10 stdlib) during `spawn`. The Bash/jq [protocol tools](protocol-tools.md),
including worker `compose-event`, also use an installed schema validator. Select
its executable with `NTM_PROTOCOL_VALIDATOR_BIN`; a worker-specific
`AGENT_MAIL_VALIDATOR_BIN` takes precedence. Retained lead operations require
check-jsonschema 0.39.0; worker composition keeps the existing Agent Mail
validator-version contract. The front door also needs the Agent Mail `am` CLI
and server, and
optionally `hcom`; its `doctor` verb checks them. Optional ecosystem tools
are separate from required NTM/tmux and the requested provider. Do not run
broad diagnostics that collect credentials. Do not install dependencies, hooks,
or shell integration unless that action is within the user's request.

## Install the swarm front door

Agentic swarms run through the plugin's front door `scripts/ntm-swarm.sh`; the
`ntm-swarm` skill finds it on `PATH` as `ntm-swarm`, then in the installed plugin
root, then at `plugins/artagon-ntm-swarm/scripts/ntm-swarm.sh` in an artagon-scripts
checkout. With the user's approval, link the front door and the mode launcher
that the NTM agent templates call (`PLUGIN` is the resolved plugin root):

```text
ln -sfn PLUGIN/scripts/ntm-swarm.sh ~/.local/bin/ntm-swarm
ln -sfn PLUGIN/scripts/ntm-agent-mode.sh ~/.local/bin/ntm-agent-mode
ntm-swarm doctor
```

The front door resolves its libraries through the link. Preserve an existing
link that points elsewhere unless the user asks to replace it.

## Terminal notifications from panes

tmux `allow-passthrough off` can block wrapped terminal notifications from a
lane before they reach the outer terminal. The front door's `passthrough`
command reads and toggles it (`FRONT_DOOR` is the packaged
`scripts/ntm-swarm.sh`):

```text
FRONT_DOOR passthrough status                    # read-only: live value, config file, persisted line
FRONT_DOOR passthrough on --dry-run              # preview; prints the plan token
FRONT_DOOR passthrough on --confirm PLAN         # live server only
FRONT_DOOR passthrough on --persist --dry-run    # preview the live change and the config edit
FRONT_DOOR passthrough on --persist --confirm PLAN
FRONT_DOOR passthrough off --persist --dry-run   # turn it back off the same way
```

Values are `on`, `all`, and `off`. `--confirm PLAN` sets the running server's
global option and reads it back. With `--persist` it also appends a
`set -g allow-passthrough VALUE # ntm-swarm passthrough` override after a
`CONFIG.bak-ntm-swarm-<UTC>` backup. It preserves all existing bytes and the
file mode, adding two newlines before the override to separate it from an
unterminated line or trailing continuation. Repeated persistence appends
another override; existing commands remain in place. The live change happens
before persistence, so an I/O failure can leave the live option changed
without the config update. The config is `NTM_SWARM_TMUX_CONFIG` when set,
else the existing `~/.tmux.conf`, else an existing `~/.config/tmux/tmux.conf`, else a new
`~/.tmux.conf`. A symlinked config is refused (exit 4): edit its target or set
`NTM_SWARM_TMUX_CONFIG` to the real file. A config edited after the dry run,
or a changed live value, makes the plan stale (exit 9). No running tmux server
exits 4; `status` reports it as `live: null`. Each toggle needs the user's
approval of the dry-run plan; `doctor --fix` and setup never toggle it.

Prefer `on`: tmux permits passthrough only from visible panes. `all` also
permits it from invisible panes, so use that broader setting only when
notifications from hidden windows are needed and the user approves it.
Passthrough alone does not guarantee an alert: the CLI's notification mode
and outer terminal must also support it. See [Claude Code notifications](hosts/claude.md#4-notifications)
and [Codex notifications](hosts/codex.md#notifications) for host settings and
their verified limits. Recheck the option after an approved change; test
notification delivery separately from Agent Mail and watcher output.

## Configuration boundary and pinned helper

Resolve the explicit configuration path first. If none was supplied,
`ntm config path` identifies NTM's target without dumping its contents; report
the selected path before any requested write. NTM loads custom agent TOML from
the `agents/` sibling of that config file. The only supported write operations
in this release install or restore the Kimi or Copilot templates there. Explain other NTM
settings without editing them. Do not dump `ntm config show`, source `.env`,
read provider credentials, or change models/approval controls globally.

Invoke the packaged [helper](../scripts/ntm_config.sh) with Bash (3.2 or newer;
`jq` and coreutils on PATH). `HELPER`, `CONFIG`, and `BACKUP` below denote
resolved absolute paths, not shell variables to evaluate blindly. Pass arguments
as distinct quoted values.

```text
bash HELPER doctor --config CONFIG
bash HELPER doctor-copilot --config CONFIG
bash HELPER install-kimi --config CONFIG
bash HELPER install-kimi --config CONFIG --apply
bash HELPER install-kimi --config CONFIG --apply --replace
bash HELPER restore-kimi --config CONFIG --backup BACKUP
bash HELPER restore-kimi --config CONFIG --backup BACKUP --apply
bash HELPER install-copilot --config CONFIG
bash HELPER install-copilot --config CONFIG --apply
bash HELPER install-copilot --config CONFIG --apply --replace
bash HELPER restore-copilot --config CONFIG --backup BACKUP
bash HELPER restore-copilot --config CONFIG --backup BACKUP --apply
```

All commands emit one line of credential-free JSON. Exits: `0` success/no-change,
`2` invalid arguments/conflict/unsafe path, `1` dependency or I/O failure.
The helper checks TOML validity with NTM itself: it copies the config (and the
template) into a private 0700 temporary directory, runs
`ntm --config COPY spawn --help`, discards the output, and reports
`invalid_toml` when NTM rejects the copy. Without `ntm` on PATH the doctor
reports `unverified` and install or restore skips that check. Do not invent
helper `inspect`, `--dry-run`, or generic config setters. Omitting `--apply` is
the dry-run. Run `doctor` for inspection.

Preview first. Apply only the requested Kimi or Copilot change at the resolved target.
For differing existing content, preserve it unless replacement was explicitly
requested; replacement requires a recorded backup. Preserve permissions and
unrelated files, reject symlinks/unsafe paths, and stop on a nonzero exit.
Record backup provenance and the helper result without printing TOML values.
Restore only the backup belonging to that target and installation. Run a fresh
doctor read-back after apply/restore; prove content and permission preservation
in temporary-root tests rather than exposing user content. If the helper is
missing or rejects a path, report the failure; do not implement an ad hoc writer.

## Provider registrations

| Provider | NTM launch selector | Settings boundary |
| --- | --- | --- |
| Claude | `--cc=1` | Retain native model and approval defaults; explicit model/effort only when supported. |
| Codex | `--cod=1` | Retain native model and approval defaults; explicit model/effort only when supported. |
| Agy | `--agy=1` | Native Antigravity, not legacy Gemini; this build's help reports a pinned model. Report that restriction instead of promising an override. |
| Agy selectable | `--agyx=1:MODEL_ID` | Custom agent template that runs `agy` with a model from `agy models`, including Neon, Carbon, Argon, and Hydrogen. Read the selected `agents/agyx.toml` for its default; this is host configuration, not a plugin-wide constant. Keep its Ask mode. |
| Copilot | `--cop=1[:MODEL[@EFFORT]]` | Custom agent template (`agents/copilot.toml`) installed via `install-copilot`; runs `copilot --no-auto-update` through `ntm-agent-mode exec cop` with optional dotted `--model` and `--reasoning-effort`. |
| Grok | `--grok=1` | Native Grok Build; verify requested model/effort in current help. |
| Kimi | `--kimi=1` | Custom agent template, not a built-in alias for another provider. Require registration under the selected config. |

Swarm lanes through the front door are `cc`, `cod`, `agy`, `agyx`, and `cop`. Grok
and Kimi registrations remain for setup and doctor checks only; they are not
NTM swarm lanes.

### Model discovery and current snapshot

Resolve `ntm config path`, then inspect only `[models]` and the selected
`agents/agyx.toml` and `agents/copilot.toml` model fields. Do not dump the whole
config or provider credentials. Check `ntm version`,
`ntm --config CONFIG spawn --help`, and `ntm --config CONFIG plugins list`
before relying on a model selector. Aliases such as `sol` or `fable` are
configuration-dependent; use verified full IDs when an exact version matters.

The following model families are a starting point for discovery, not a universal
default or a promise of account access (always verify against live CLI catalogs):

| Lane | Verified model IDs or families | Evidence and limits |
| --- | --- | --- |
| Claude `cc` | `claude-opus-5-5`, `claude-fable-5-2`, `claude-sonnet-5-5`, `claude-haiku-5-5` | Current Claude Code model docs and installed CLI. Provider/account and minimum-CLI-version restrictions apply. |
| Codex `cod` | `gpt-6.2-astra`, `gpt-6.2-sol`, `gpt-6.1-terra`, `gpt-6-luna` (plus `gpt-6.1-sol`, `gpt-6-astra`) | Refreshed local Codex model catalog, cross-checked with current OpenAI docs. Astra 6.2, Sol 6.2/6.1, and Terra 6.1 advertise `ultra`; Luna 6 does not. |
| Agy Neon `agyx` | `gemini-4-neon-low`, `gemini-4-neon-medium`, `gemini-4-neon-high`, `gemini-4-neon-xhigh` | Live `agy models`; effort is encoded in the full ID. Read `agents/agyx.toml` for the host default. |
| Agy Carbon/Argon `agyx` | `gemini-4-carbon-low`, `gemini-4-carbon-medium`, `gemini-4-carbon-high`; equivalent `gemini-4-argon-*` IDs | Live `agy models`; `low`, `medium`, and `high` are available. |
| Agy Hydrogen `agyx` | `gemini-4-hydrogen-low`, `gemini-4-hydrogen-medium`, `gemini-4-hydrogen-high`, `gemini-4-hydrogen-xhigh` | Live `agy models`; effort is encoded in the full ID. |
| Other Agy `agyx` choices | `gemini-pro-orchestrator-neon`, `gemini-pro-orchestrator`, `gemini-pro-orchestrator-argon`; `gemini-3.8-flash-*`, `claude-opus-5-5-*`, `claude-sonnet-5-5-*` at low/medium/high; `gpt-oss-120b-medium` | Use exact entries from live `agy models`; availability differs from the native Claude CLI. |
| Built-in Agy `agy` | Gemini 4 Argon (High) in the checked NTM build | Pinned by NTM; the front door refuses `agy=N:MODEL`. Use registered `agyx` for selectable models. |
| Copilot `cop` | `claude-sonnet-5.5` (default), `claude-opus-5.5`, `claude-haiku-5.5`, `gpt-6.1-sol`, `gpt-6-astra`, `gpt-6-sol`, `gpt-6-luna`, `gpt-5.3-codex`, `mai-code-1.1-flash`, `gemini-3.8-flash`, `grok-4.7` (plus org-policy-gated `gpt-6.2-astra`, `gpt-6.2-sol`, `claude-fable-5.2`) | Live Copilot CLI `/model` catalog and GitHub Copilot model docs. Uses dot-versioned Claude IDs; NTM has no `[models.copilot]` alias table and Copilot has no non-interactive `models` CLI. |

For a refresh, use `agy models`, the current Codex catalog (check its fetch
time), the installed Claude CLI version plus current official model docs, and
Copilot's `/model` picker plus GitHub Copilot docs. Read only model metadata
from any local cache. An ACP adapter's model list can lag the native CLI (for
example, advertising an older model tier after the native CLI and official docs
already support a newer release). Report that difference instead of downgrading the native NTM
configuration from adapter metadata alone.

This reference table does not authorize changing defaults or context limits. In the
checked Codex catalog, Sol 6.2/6.1 and Terra 6.1 had `context_window=500000`
while Astra 6.2 and Luna 6 had `context_window=272000`, all with a distinct
`max_context_window=872000`; do not substitute a provider API maximum for the
CLI's active window. Current Claude docs list a native 1M window for the
Claude models listed above. Agy's listing does not establish its context limits.

Sources: [Claude Code model configuration](https://code.claude.com/docs/en/model-config),
[OpenAI model catalog](https://developers.openai.com/api/docs/models),
[Agy CLI model selection](https://antigravity.google/docs/cli/headless), and
[Supported AI models in GitHub Copilot](https://docs.github.com/en/copilot/reference/ai-models/supported-models).
Native listings establish advertised availability; config validation and
spawn previews establish neither live model responses nor skill discovery.

After requested template installation, inspect `ntm --config CONFIG plugins list`
and `ntm --config CONFIG spawn --help` to confirm Kimi registration and its
dynamic flag. Keep Kimi's configured model unless a supported explicit model
was requested. The template supports optional quoted model substitution; it
does not establish effort or system-prompt support even if NTM prints generic
`N[:model[:effort]]` help. Reject unsupported qualifiers. Never add permission
bypass flags. Registration alone does not prove readiness or a live response.

The verified Kimi live run needed session-local `NODE_USE_SYSTEM_CA=1` to use
the existing OS trust store. On a TLS failure, diagnose the certificate/trust
error and whether the actual provider process received that setting. Apply it
only to the authorized Kimi session launch environment, then verify with a
bounded live check. Do not assume an existing tmux server inherits the caller's
environment. Never disable TLS verification, add insecure flags, or set
`NODE_TLS_REJECT_UNAUTHORIZED=0`; do not edit global configuration or install
trust roots as a workaround. If existing OS trust cannot establish TLS, report
`BLOCKED` with sanitized diagnostics instead of retrying insecurely.
