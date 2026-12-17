---
name: artagon-agent-skill
description: 'Use when authoring, auditing, or packaging portable Agent Skills for APM, including SKILL.md metadata, triggers, MCP declarations, manifests, install docs, and eval cases. Do not use for running eval swarms, writing MCP server code, MCP operations, or ordinary docs.'
license: MIT
compatibility: Requires Python 3.10+. APM 0.29.0+ and skills-ref are optional for the packaging checks.
metadata:
  owner: artagon
  version: "0.1.0"
  verified: "2026-11-15"
---

# Agent skill authoring

Skill marker: `artagon-agent-skill/artagon-agent-skill/v1`.

This skill turns a capability into one spec-clean `SKILL.md` and declares
its MCP servers once. APM and the plugin manifests then project both into
each harness. The facts in the references were verified on 2026-11-15.
Platform paths and limits change, so re-check a value against its source
before you use it in a release. The [sources](references/sources.md) list
the primary pages and the values that are still unverified.

## Choose the primitive first

| Need | Use |
| --- | --- |
| Facts that are always true (build command, layout) | `AGENTS.md` / `CLAUDE.md` / `GEMINI.md` |
| A repeatable procedure, loaded on demand | A skill |
| Live data, auth, or controlled side effects | An MCP server, plus a skill for the workflow |
| Context isolation or parallel work | A subagent |
| A risky operation that a person must start | An explicit-only skill |
| A typed, callable interface | An MCP tool or a script with CLI flags |

The Agent Skills spec has no typed-function format. Do not put JSON schemas,
credentials, or durable state in `SKILL.md`.

## Procedure

1. Classify the request. Then read only the matching reference:

   | Request | Reference |
   | --- | --- |
   | New skill, rewrite, description, triggers | [authoring](references/authoring.md) |
   | Paths, trust gates, budgets per harness | [harness matrix](references/harness-matrix.md) |
   | Add or review MCP servers in a skill or plugin | [MCP bundling](references/mcp-bundling.md) |
   | `apm.yml`, manifests, CI, release, install docs | [packaging](references/packaging.md) |
   | Supply chain, secrets, permissions | [security](references/security.md) |
   | Trigger and behavior evals | [evals](references/evals.md) |

2. Lint before you edit, and again after. Resolve the script relative to
   this `SKILL.md`:

   ```bash
   python3 scripts/lint_skill.py path/to/skill-dir
   python3 scripts/lint_skill.py --plugin-dir path/to/plugin
   ```

   `ERROR` blocks a release. Fix or justify each `WARN`. `--json` gives
   machine-readable findings.
3. Keep the frontmatter to the six spec keys: `name`, `description`,
   `license`, `compatibility`, `metadata`, `allowed-tools`. Put a
   harness-only control in a sidecar or a per-target build (authoring §3).
4. Write the description as the router. Put the capability and the trigger
   terms in the first 200 characters, and add one exclusion. Use third
   person.
5. Keep the body short: under 500 lines and about 5,000 tokens. Use a
   router to `references/*.md`, one level deep. Move fragile steps into
   `scripts/` that run and print actionable errors.
6. Declare each MCP server once, pinned and with a tool allowlist. Prefer a
   remote Streamable HTTP server with OAuth. Name the server in
   `compatibility`, and refer to its tools by capability, not by a
   qualified tool name.
7. Make every skill with side effects explicit-only in Claude Code and
   Codex.
8. Write install docs for every harness. Each one gives the file that the
   harness reads, the secret names, and its trust or approval step.
   Antigravity included: Agy trusts the exact workspace folder, so a
   linked worktree needs its own approval. Copilot cloud agent has no
   config file: it is set in the repository's Settings → Copilot → MCP
   servers, with `COPILOT_MCP_*` secrets and no OAuth remote servers.
   Ship that JSON in `docs/`.
9. Write evals before you tune the wording: should-trigger prompts,
   near-miss negatives, and behavior cases with checkable expectations.
10. Package and verify (packaging). Report each claim at its evidence level.
   A staged or packed file does not prove discovery or invocation.

## Rules

- Never write a secret into a skill, a script, `apm.yml`, `.mcp.json`,
  `mcp.json`, or an extension manifest. Use OAuth or the secret store of
  the harness.
- Never gate CI on these:
  - `apm install --dry-run`: it downgrades content-hash mismatches.
  - `--force`: it skips the hidden-Unicode scan.
  - `--trust-transitive-mcp`: it accepts MCP servers from transitive
    packages without review.
- Never hand-write a transport stanza for a service that a repository
  controller owns. In artagon-scripts, `scripts/mcp.sh` and
  `scripts/sync-mcp.sh` own those stanzas.
- Never invent a platform limit. Mark an undocumented value as
  `unspecified`.
- Change only the skill or plugin that the user named. Regenerate generated
  files with their generators. Do not edit them by hand.

## Harmless invocation

Example: `artagon-agent-skill lint plugins/artagon-tgrep`.

Run `python3 scripts/lint_skill.py --plugin-dir plugins/artagon-tgrep` and
report the findings. Report `mutations=none`.

## Output contract

Return these items:

- The files that you created or changed.
- The lint result, as error and warning counts, and each remaining `WARN`
  with its reason.
- The description, with its character count.
- The MCP servers, with transport, pin, and tool allowlist.
- The evidence level for each claim (M, S, P, N, D, I, R, or H).
- Each value that you could not verify, marked `unspecified`.
