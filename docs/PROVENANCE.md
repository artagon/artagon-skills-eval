# Repository Provenance

`artagon-skills-eval` was bootstrapped as a clean greenfield repository extracted from committed assets in `artagon/artagon-scripts`.

## Origin Snapshot

| Field | Value |
| --- | --- |
| Origin Repository | `github.com/artagon/artagon-scripts` |
| Origin Commit SHA | `4bc7df28c98704b344c91fce2c710d182a72144b` |
| Origin Commit Timestamp | `2026-11-23 12:38:14 -0500` |
| Origin Commit Subject | `Merge pull request #35 from artagon/feat/add-minijinja-skills` |
| Extraction Method | Clean `git archive <ORIGIN_SHA>` (zero dirty working-tree contamination) |
| Bootstrap Strategy | Clean greenfield `git init -b main` with explicit provenance (`Origin-Repo` trailer) |

## Extracted Committed Asset Lineage

| Destination in `artagon-skills-eval` | Origin Path in `artagon-scripts@4bc7df28` |
| --- | --- |
| `docs/adr/0005-scientific-evidence-admission.md` | `docs/adr/0005-scientific-evidence-admission.md` |
| `docs/adr/0006-staged-locked-nix-environment.md` | `docs/adr/0006-staged-locked-nix-environment.md` |
| `docs/adr/0007-explicit-skillopt-ntm-backend.md` | `docs/adr/0007-explicit-skillopt-ntm-backend.md` |
| `docs/adr/0009-harness-eval-dual-auth-and-keychain-separation.md` | `docs/adr/0009-harness-eval-dual-auth-and-keychain-separation.md` |
| `docs/adr/0010-harness-eval-ephemeral-cao-and-tmux-isolation.md` | `docs/adr/0010-harness-eval-ephemeral-cao-and-tmux-isolation.md` |
| `docs/adr/0011-harness-eval-four-layer-trace-and-duckdb-store.md` | `docs/adr/0011-harness-eval-four-layer-trace-and-duckdb-store.md` |
| `docs/adr/0012-standalone-capability-driven-artagon-harness-eval.md` | `docs/adr/0012-standalone-capability-driven-artagon-harness-eval.md` |
| `docs/adr/0015-waza-and-dspy-gepa-harness-eval-bridges.md` | `docs/adr/0015-waza-and-dspy-gepa-harness-eval-bridges.md` |
| `docs/adr/0016-unified-subscription-skill-eval-and-adapter-architecture.md` | `docs/adr/0016-unified-subscription-skill-eval-and-adapter-architecture.md` |
| `skills/{harness-eval,harness-eval-author,harness-eval-trace}/` | `plugins/artagon-harness-eval/skills/` |
| `examples/` | `plugins/artagon-harness-eval/examples/` |
| `packages/artagon-eval-core/src/artagon_eval_core/data/schemas/` (9 schemas) | `plugins/artagon-harness-eval/src/artagon_harness_eval/data/schemas/` |
| `packages/artagon-eval-core/src/artagon_eval_core/data/schemas/skill-eval-result.schema.json` | `configs/skill_eval_result.schema.json` |
| `packages/artagon-eval-core/src/artagon_eval_core/data/harnesses/` (6 YAMLs) | `plugins/artagon-harness-eval/src/artagon_harness_eval/data/harnesses/` |
| `packages/artagon-eval-core/src/artagon_eval_core/data/providers.json` | `plugins/artagon-harness-eval/configs/art-swarm/providers.json` |
| `packages/artagon-eval-core/src/artagon_eval_core/data/keychain-services.json` | `plugins/artagon-harness-eval/src/artagon_harness_eval/data/keychain-services.json` |
| `flake.lock` | `plugins/artagon-harness-eval/nix/harness-eval/flake.lock.in` |

## Vendored Local Engineering Skills (`.agents/skills/`)

Project-local engineering skills are committed under `.agents/skills/` (exposed via `.claude/skills -> ../.agents/skills`, excluded from the ADR-0006 Nix public source allowlist and `apm.yml` offline `dependencies.apm: []`).

| Destination in `artagon-skills-eval` | Origin & Upstream Attribution | Date / Compatibility |
| --- | --- | --- |
| `.agents/skills/{py-cli,py-concurrency,py-config,py-craft-refactor,py-durable-jobs,py-errors,py-fastapi,py-functional-arch,py-observability,py-packaging-uv,py-performance,py-persistence,py-pydantic-adts,py-quality-gates,py-review,py-security,py-testing,py-type-design}/` (`18` `artagon-python v3.0.0` skills, `76` CI-pinned Python `ast-grep` rules, and Tier-0 stdlib review/Stop-hook scripts) | Synced offline from `artagon/artagon-scripts` `plugins/artagon-python/skills/` (`artagon-python v3.0.0`, conjunctive `Apache-2.0 AND MIT`: Copyright (c) 2026 Artagon Apache-2.0 clean-slate `v3.0.0` refactor; historical lineage from Existential Birds, LLC `existential-birds/beagle` commit `612575e0cccdfa9216b76752453e2e841f8a9c01` Apache-2.0 and Seth Hobson `wshobson/agents` commit `c15b108a8d2fa853140b811e2dffdc30bd0ce788` MIT; verbatim notices in each skill's `THIRD_PARTY_NOTICES.md` and `.agents/THIRD_PARTY_NOTICES-artagon-python.md`) | 2026-11-29 (`artagon-python==3.0.0`, Python `3.12`–`3.14+`) |
| `.agents/THIRD_PARTY_NOTICES-artagon-python.md` | Consolidated Apache-2.0 and MIT third-party attribution and license texts copied from `artagon/artagon-scripts` `plugins/artagon-python/{NOTICE,LICENSES/Apache-2.0.txt,LICENSES/MIT-wshobson.txt}` | 2026-11-29 |
| `.agents/skills/{dspy-optimize-anything,dspy-gepa-reflective,dspy-evaluation-suite,dspy-signature-designer,dspy-custom-module-design,dspy-output-refinement-constraints,dspy-debugging-observability,dspy-fundamentals}/` | Vendored offline from `artagon/artagon-scripts` `plugins/artagon-dspy/skills/` (upstream lineage: `artagon/artagon-ai-skills` commit `761641b`, adapted from MIT-licensed `OmidZamani/dspy-skills` and `intertwine/dspy-agent-skills`) | 2026-11-27 (`dspy==3.5.0`, `gepa==0.1.4`) |
| `.agents/THIRD_PARTY_NOTICES-artagon-dspy.md` | Verbatim MIT third-party attribution copied from `artagon/artagon-scripts` `plugins/artagon-dspy/THIRD_PARTY_NOTICES.md` (Copyright (c) 2025 Omid Zamani; Copyright (c) 2026 Bryan Young) | 2026-11-27 |

## Why Clean Greenfield Over `git subtree split`

Pre-extraction evaluation history in `artagon-scripts` spanned four separate trees (`plugins/artagon-harness-eval/`, `scripts/skill_eval/`, `scripts/lib/skill_experiment_*`, and root `nix/`). A `git subtree split` on `plugins/artagon-harness-eval/` would drop half of the evaluation commit history while permanently importing monorepo APM checksum churn and legacy god-files. Pre-extraction history remains intact in `artagon/artagon-scripts` at commit `4bc7df28c98704b344c91fce2c710d182a72144b`.
