---
trigger: model_decision
description: "Apply when creating or editing OpenSpec changes, repository documentation (README.md, ABOUT.md, docs/, AGENTS.md), or ast-grep rules under sgconfig.yml and rules/."
---

# Project Rule (`artagon-skills-eval`): OpenSpec, Documentation Ownership, and `ast-grep` CLI

Apply when planning behavior changes, editing specifications or documentation, or authoring structural `ast-grep` rules.

## OpenSpec `2.4.0` Change Governance

- Run `openspec list` before planning or implementing behavior changes, and inspect `openspec status --change <change-id>`.
- Read `openspec/project.md`, `openspec/AGENTS.md`, and the target change's `proposal.md`, `specs/`, `design.md`, and `tasks.md` before modifying spec text.
- Follow the local `spec-driven-evidence` schema configured in `openspec/config.yaml`.
- Keep capability specs normative (`SHALL`/`MUST`), concise (`< 450` chars per requirement body), and scenario-backed (`GIVEN`/`WHEN`/`THEN`).
- Never check off tasks or claim verification without observed proof in the same worktree.
- Run `openspec validate --all --strict` before handoff or commit.

## Documentation Ownership

- `README.md` owns operator quickstarts, installation, CLI reference, badges, and verification commands.
- `ABOUT.md` owns the executive overview, design guarantees, capability domains, workspace layout, and CI/release pipeline.
- `docs/python-architecture-rules.md` owns the cross-repository mapping (`artagon-scripts` <-> `artagon-skills-eval`) and rule index; keep detailed enforceable rules in `.claude/rules/`, `.agents/rules/`, and `.codex/rules/` rather than duplicating prose.
- Update both `README.md` and `ABOUT.md` when a supported CLI, packaging entry point, or verification gate changes.
- Use repository-relative links for local files; never embed machine-local paths or `file://` URIs in committed documentation.

## `ast-grep` CLI-Only Policy

- Run `ast-grep run`, `ast-grep scan`, and `ast-grep test` directly via the `ast-grep` CLI from the repository root so `sgconfig.yml` applies.
- Do not register or use an `ast-grep` MCP server in this repository.
- Prefix generic reusable Python `ast-grep` rules with `py_rule_` and project-specific harness/eval rules with `ase_rule_`; keep snapshot tests passing via `ast-grep test --config sgconfig.yml && ast-grep scan --config sgconfig.yml`.
