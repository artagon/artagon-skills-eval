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

## Polyglot `agent-gen` Monorepo Integration Decisions

Locked operator and council architecture decisions for integrating `artagon-agent-gen` (Hybrid Python + Rust hooks runtime + reconciled future Rust CLI roadmap) into this unified polyglot monorepo:

| Decision | Locked Contract |
| --- | --- |
| **1. Polyglot Scope (`A1`)** | Import Hybrid Python `packages/artagon-agent-gen/` (Wave 0–2C: 11 agents, 12 MCP providers, AST `lint`/SARIF, 31 embedded provider schemas, `hook-policy/v1`, Rust delegation bridge), Rust `rust/agent-gen-hooks-rs/` (`hook-policy`, `hook-ipc`, `hook-server`; binaries `agent-gen-hooks` and `agent-gen-hook-dispatch`), and the semantically reconciled `openspec/changes/rust-agent-gen-v3/` change (`0/32` unchecked, targeting future `rust/agent-gen-rs/`; `rule-gen/v2` workspace-rules schema ownership stays in this repository). |
| **2. Pinned Import Commit (`A2`)** | Import strictly via explicit-path `git archive` from `artagon/artagon-scripts` commit `02361f63286e6022cafbd6ae6eceaa93dfe24286` (`merge/all-worktrees-2026-12-14`, including PR #55 Hybrid Python+Rust and post-PR-#55 Rust hooks security hardening `VF-H4..H5`, `VF-M1`, `VF-L1..L5`). Keep upstream checkouts untouched. |
| **3. Rust Workspace Layout (`A3`)** | Isolate `rust/agent-gen-hooks-rs/` as a dedicated Cargo workspace under `rust/`, keeping root `[tool.uv.workspace] members = ["packages/*"]` Python-only for `uv` and isolating MSRV `1.89` + async/TLS/HTTP/OTLP from future `rust/agent-gen-rs/`'s MSRV `1.95` + zero-async/TLS/HTTP `deny.toml`. |
| **4. Branch & History Split** | Land baseline runtime, governance, `Makefile`, and OpenSpec `2.4.0` work cleanly from `main` (`350e645`, baseline commit `0d4763d`), preserving the unchecked `0/12` `automate-subscription-eval-auth` OpenSpec change isolated on `openspec/automate-subscription-eval-auth` (`d4f585b`). |
| **5. `grok` Hook Path Divergence** | Document `.grok/settings.json` (`artagon-eval-core`) versus `.grok/hooks` (`artagon-agent-gen`) in the reviewed harness parity divergence table without enabling unsupported `grok` execution until verified against current Grok CLI documentation. |
| **Technical Locks** | Pin OpenSpec CLI to `2.4.0` across `.github/ci/openspec/{package.json,package-lock.json}`, docs, rules, and `make openspec-check`; rename the first `agent-gen-cli` requirement header to `Workspace-integrated Tier-2+3 Python package with isolated sdist/wheel contract` in both promoted base specs and `rust-agent-gen-v3` deltas. |
