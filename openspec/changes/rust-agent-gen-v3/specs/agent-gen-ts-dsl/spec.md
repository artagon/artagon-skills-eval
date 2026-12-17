# Capability: agent-gen-ts-dsl

## ADDED Requirements

### Requirement: Encapsulated TypeScript-first DSL port (`DslEnginePort`) and default-on `ts-dsl` Cargo feature
`agent-gen-ports` SHALL define zero-3P `DslEnginePort` accepting confined sources, optional entrypoint, and `&TrustToken<'_, DynamicDsl>`, returning `Result<DomainJsonValue, DomainError>`. `agent-gen-dsl` SHALL sit behind default-on feature `ts-dsl` in `agent-gen-cli` (feature-off exits `6/dsl_unsupported`). Only `agent-gen-dsl` MAY depend on `oxc 0.137` and `rquickjs 0.15` (`loader`), with zero `dsl -> engine` edge.

#### Scenario: `DslEnginePort` isolates `oxc` and `rquickjs` with zero sibling coupling and clean feature-off fallback
- GIVEN `rust/agent-gen-rs/` with `agent-gen-dsl` implementing `DslEnginePort` behind default-on Cargo feature `ts-dsl`
- WHEN `cargo run --locked -p xtask -- deps`, `cargo deny check bans`, `cargo-public-api`, and a `ts-dsl`-disabled build invoked on a `.ts` spec execute
- THEN only `agent-gen-dsl` SHALL depend on `oxc_*` and `rquickjs` (banning `rust-alloc`, `allocator`, `bindgen`, `full`, and `dyn-load`), zero edge SHALL exist between `agent-gen-dsl` and `agent-gen-engine`, zero foreign types SHALL appear publicly, and feature-off builds SHALL exit `6` (`dsl_unsupported`) on `.ts`.

### Requirement: Explicit `--allow-ts-dsl` trust gate across all five CLI domains and confined single-read loading
Shared `SpecRef` (`.ts[:entrypoint]`) and `--allow-ts-dsl` SHALL wire `.ts` loading across all `5` CLI domains with all `6` `define*` helpers + `extendAgent`/`withOverrides`. Without `--allow-ts-dsl`, invocation SHALL exit `6` (`dsl_trust_required`) with zero file reads. Authorized loads SHALL use `ReadRoot` once (regular, non-writable, owner-checked, `<= 1 MiB`, `<= 32` files) and log path + SHA-256 on `stderr`.

#### Scenario: Untrusted `.ts` performs zero reads, unsafe `.ts` modes exit `4`, and all six `define*` helpers work across all five domains
- GIVEN valid `.ts` specs covering all `6` `define*` helpers plus a confined `./_shared/base.ts` import, `AGENT_GEN_ALLOW_TS_DSL=1` set in env, symlinked/writable/foreign-UID `.ts` files, and an escaping `../outside.ts` import
- WHEN untrusted `.ts` runs under a read-count probe, unsafe `.ts` runs with `--allow-ts-dsl`, and authorized `.ts` runs across all `5` CLI domains
- THEN untrusted `.ts` SHALL exit `6` with zero file reads, unsafe `.ts` files and escaping imports SHALL exit `4`, and authorized `.ts` specs SHALL log `TerminalSafe` path + SHA-256 on `stderr` and compile cleanly.

### Requirement: In-process `oxc 0.137` AST validation/rewriting and null VM module loader
`agent-gen-dsl` SHALL transform TS via `oxc 0.137`, stripping type imports/exports, rejecting `ImportExpression`, rewriting `"artagon-agent-gen"` imports to `const` prelude bindings, and bundling confined `./` imports (`<= 1 MiB`, `<= 32` files, cycle-checked). `rquickjs 0.15` (`loader`) SHALL install a null fail-closed loader, freeze intrinsics/prelude, enforce `32 MiB`/stack/`2,000 ms` caps, and drain microtasks in-guard.

#### Scenario: Confined relative imports, frozen prelude rewrites, resource caps, and async `import()` microtask traps enforce isolation
- GIVEN authorized `.ts` fixtures with `import type`, `"artagon-agent-gen"` imports, confined `./_shared/base.ts` vs cyclic/`> 32`-file graphs, `while (true) {}`, memory/regex bombs, and `Function("return import('fs')")()`
- WHEN `agent-gen --allow-ts-dsl validate <spec.ts>` runs on each fixture
- THEN valid imports SHALL evaluate deterministically with zero external loads, budget exhaustion SHALL exit `3` (`policy_violation`) within `<= 2,200 ms`, and cyclic/`> 32`-file/`ImportExpression`/drained `import()` rejections SHALL exit `2`.

### Requirement: Active-guard value extraction, sparse-array/`Proxy` safety, and non-JS error formatting
Value extraction MUST run inside the active guard in order: (1) visited-node (`<= 65,536`) and depth (`<= 64`) caps, (2) raw internal tags (`is_proxy`/`is_function`/`is_promise`/exotics) before property lookup, (3) plain prototype check, (4) dense-array check (`length <= 65,536`), and (5) own-data extraction rejecting forbidden JS types and coercing `-0 -> 0`. Error formatting MUST NEVER call JS `toString()` or getters.

#### Scenario: Adversarial `Proxy` traps, sparse-array bombs, coercion edge cases, and hostile thrown errors fail closed
- GIVEN authorized `.ts` fixtures returning a `Proxy` with throwing traps, sparse arrays, exotic builtins, getters, cycles, `__proto__`/`Symbol`, `BigInt`/`NaN`/`> 2^53-1`/lone surrogates, `{ opt: undefined }`/`[undefined]`, `-0`, and a hostile thrown object
- WHEN `agent-gen --allow-ts-dsl validate <spec.ts>` runs on each fixture
- THEN `{ opt: undefined }` and `-0 -> 0` SHALL succeed deterministically, and every forbidden type, trap, bomb, or hostile error SHALL exit `2` with zero JS trap execution, non-secret coordinates, and zero secret echoes.

### Requirement: Zero-setup TypeScript declaration generation (`agent-gen schema --ts`)
`agent-gen schema --ts` SHALL export deterministic single-file `agent-gen.d.ts` assembled from `agent-gen-engine` (`formats/`) Wire DTOs via `ts-rs 12` (`serde-compat`, no `format`) plus all `6` `define*` helpers and `extendAgent`/`withOverrides` from one shared table. `--ts` selects `.d.ts` output, `--format`/`-f` selects error format, and `-o <path>` writes through `WriteRoot` with empty `stdout`, requiring zero Node.js or `npm`.

#### Scenario: `agent-gen schema --ts` emits deterministic `.d.ts` synchronized with Wire DTOs, passing positive and rejecting negative `tsc` contracts
- GIVEN the `v3.0.0` binary and positive + negative `.ts` contract fixtures covering every `define*` helper, `extendAgent`/`withOverrides`, and Wire DTO
- WHEN `agent-gen schema --ts` runs twice (and with `-o agent-gen.d.ts`) and dev CI runs `tsc --noEmit` on positive and negative fixtures
- THEN both stdout runs SHALL be byte-identical LF-only `.d.ts`, every union tag SHALL match Draft 2020-12 exports, positive fixtures SHALL pass `tsc` and evaluate cleanly, and negative fixtures SHALL fail `tsc`.

### Requirement: Fail-closed handling of legacy Python DSL (`.py[:fn]`)
`agent-gen` `v3.0.0` SHALL NOT embed `pyo3` or execute Python source. Any `.py` or `.py:<entrypoint>` spec reference across any of the `5` CLI domains SHALL fail closed with `ExitCode::TrustDenied` (`6`) and `ReasonCode::DslUnsupported`, whether or not `--allow-python-dsl` or `--allow-ts-dsl` is supplied, and MUST NOT fall back to a sibling `.yaml` or `.ts` file.

#### Scenario: Legacy `.py` spec fails closed with `dsl_unsupported` across all five CLI domains even alongside sibling YAML
- GIVEN a workspace containing `.py` specs alongside sibling `.yaml` files across agent, `mcp`, `skills`, `hooks`, and `plugins` bundles
- WHEN `agent-gen compile agents.py`, `agent-gen --allow-python-dsl compile agents.py:build_bundle`, and `mcp`/`skills`/`hooks`/`plugins` commands run on `.py` specs
- THEN every invocation SHALL exit `6` (`ExitCode::TrustDenied`) with `reason_code: "dsl_unsupported"` and write zero files.
