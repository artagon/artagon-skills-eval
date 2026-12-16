# Verification

| Check | Command or method | Status |
| --- | --- | --- |
| Draft OpenSpec validation | Repository CI lockfile with OpenSpec `2.1.0`, `openspec validate --all --strict` | Passed before review, 5 items |
| Read-only review integrity | `ntm-swarm tree-verify` on the pre-review baseline | Passed before lead revisions |
| Final OpenSpec validation | Repository CI lockfile with OpenSpec `2.1.0`, `openspec validate --all --strict` | Passed after closure edits, 5 items |
| Closure review integrity | `ntm-swarm tree-verify` on the revised-plan baseline | Passed before final lead edits |
| Provider follow-up integrity | `ntm-swarm tree-verify` on the snapshot used by the Antigravity and Copilot review | Passed before incorporating Antigravity findings |
| Provider follow-up scope | Read-only NTM terminal review | Antigravity report captured. Copilot review blocked by monthly quota |
| Provider follow-up OpenSpec validation | Repository CI lockfile with OpenSpec `2.1.0`, `openspec validate --all --strict` | Passed after provider refinements, 5 items |
| Cross-platform planning validation | Repository CI lockfile with OpenSpec `2.1.0`, `openspec validate --all --strict` | Passed, 5 items |
| Native Linux launch and credential isolation | Inert host tests and four live provider rows in [task 6.1](tasks.md#6-verify-linux-and-macos-release-acceptance) | Not run |
| Native macOS launch and credential isolation | Inert host tests and four live provider rows in [task 6.1](tasks.md#6-verify-linux-and-macos-release-acceptance) | Not run |
| Unit, boundary, and property contracts | `uv run --frozen pytest -q` and `HYPOTHESIS_PROFILE=ci uv run --frozen pytest -m property --fail-on-skip -q` | Not run |
| Offline packaging | `uv run --frozen harness-eval-nix-check --offline` and `nix build .#checks.x86_64-linux.offline --no-link --no-write-lock-file` | Not run |
| Implementation gates | Commands in [repo verification instructions](../../../AGENTS.md#verification-commands) | Not run |
| Clean-wheel and Nix host launch, live route, refresh, and trace coverage | Per-host evidence required by [tasks](tasks.md) | Not run |

## Remaining gaps

Implementation and provider qualification are pending. Completion requires native subscription, isolation, renewal, and trace evidence for all four providers on Linux and macOS. Antigravity live verification requires explicit selection and separate authorization.
