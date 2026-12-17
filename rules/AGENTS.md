# Structural `ast-grep` Rules Instructions (`rules/`)

Directory-scoped instructions for authoring and maintaining `ast-grep` rules under `rules/` and snapshot tests under `rule-tests/`.

## Applicable Native Rules

- [`ase_rule_workspace_openspec_and_docs.md`](../.agents/rules/ase_rule_workspace_openspec_and_docs.md)
- [`ast-grep-rules` skill](../.agents/skills/ast-grep-rules/SKILL.md)

## Code Review Rules

### Rule Portability and Naming

- Prefix generic reusable Python rules with `py_rule_` and target both `src/**/*.py` and `packages/*/src/**/*.py` with zero repo-specific literals.
- Prefix `artagon-skills-eval`-specific harness or workspace rules with `ase_rule_`.
- Preserve the original committed baseline rule IDs (`no-dict-str-any-in-domain`, `no-mutable-module-globals`, `no-silent-except`, `no-sys-path-mutation`, `static-redacted-literal-const-only`) unless an OpenSpec change updates all references.

### Verification

- Every rule in `rules/python/*.yml` MUST have a matching positive/negative test in `rule-tests/` and snapshot in `rule-tests/__snapshots__/`.
- Run `ast-grep test --config sgconfig.yml && ast-grep scan --config sgconfig.yml` directly via the `ast-grep` CLI (never MCP) before handoff.
