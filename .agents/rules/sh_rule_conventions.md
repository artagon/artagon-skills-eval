---
trigger: glob
globs: "**/*.sh, *.sh"
description: "Generic Shell scripting rules for explicit Bash/POSIX dialect declarations, Google Shell Style, defensive error/cleanup contracts, and mandatory shell gates."
---

# Shell Rule: Dialect Contracts, Style, and Defensive Gating

Apply to all `.sh` shell scripts and shell libraries.

## Dialect Declaration and Style

- Declare the target shell dialect explicitly (`Bash 4.4+` or POSIX `sh`) via shebang and header comment.
- Follow Google Shell Style adaptations:
  - `lower_snake_case` for local variables and functions,
  - `namespace::lower_snake_case` for library functions,
  - `readonly` `UPPER_SNAKE_CASE` for constants,
  - double-quote variable expansions (`"${var}"`),
  - separate `local` declaration from command substitution (`local out; out="$(cmd)"`) so exit codes are never masked by `local`.

## Defensive Failure and Lifecycle Contracts

- Never silence failing helpers or hide `stderr` or non-zero exit codes.
- Clean up temporary files and background helpers with explicit `trap` handlers that preserve the original exit status.
- Validate required commands, arguments, and non-empty target paths before running mutating or destructive operations.

## Mandatory Verification Gates

Gate every touched shell script before handoff:

- Syntax check: `bash -n <script.sh>` (or `sh -n <script.sh>` for POSIX scripts).
- Static analysis & formatting: run the project shell quality gate (`shell-gate.sh`, `shellcheck`, and `shfmt` for the declared dialect).
