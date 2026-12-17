---
trigger: glob
globs: "packages/*/src/**/*.py, src/**/*.py, packages/*/tests/**/*.py, tests/**/*.py, pyproject.toml, packages/*/pyproject.toml"
description: "Project-specific artagon-skills-eval domain typestates, HarnessProfile externalization, prior-art pins, ADR-0012 shims, and import-linter boundaries."
---

# Project Rule (`artagon-skills-eval`): Domain Contracts, Prior-Art Pins, and Shims

Workspace-specific specialization of the generic `py_rule_*` standards for `artagon-skills-eval`. Where this workspace standardizes stricter functional primitives than upstream reference examples, these rules take precedence.

## Concrete Workspace Typestates and Domain Primitives

- **Frozen domain base:** Inherit domain records from `FrozenModel` in `artagon_eval_core.domain.types`.
- **Manifest lifecycle:** `DraftProtocol -> ResolvedProtocol -> FrozenManifest` (`FrozenManifest` omits `.with_arm_override()`).
- **Auth and budget:** Discriminated union `SubscriptionAuth | ApiKeyAuth`. `SubscriptionAuth` forbids `api_key_ref` and `provider_override` (`extra="forbid"`); `ApiKeyAuth` requires `FiniteBudget` (`max_cost_usd` or `max_tokens > 0`).
- **Holdout quarantine:** Separate `TrainEvalCase`, `ValEvalCase`, and `TestEvalCase`. Optimizers accept only `QuarantinedSuiteSplit` / `QuarantinedOptimizerCorpus` (never `TestEvalCase`) and emit receipts with `test_executions: Literal[0] = 0`.
- **Gate and promotion proof:** Closed `GateAccepted | GateRejected | GateBlocked` ADT; `PromotionPatch` constructs only from a `GateAccepted` proof token.
- **Capability-sealed `RedactedStr`:** Minted exclusively by `SecretScrubberPort.scrub()` / `SecretVault.scrub()` or compile-time `static_redacted_literal()` (enforced by `rules/python/static-redacted-literal-const-only.yml`). Raw `str` is a compile-time and runtime error on `EvalError`, `ErrEnvelope`, traces, and verdicts.
- **Nominal primitives:** Use `CampaignId`, `TrialId`, `ArmId`, `TaskId`, `SafeId`, `SkillId`, `Sha256Hex`, `RelativeRepoPath`, and `ConfinedScratchPath`.
- **Error algebra and CLI emitter:** Return `EvalResult[T] = Result[T, EvalError]` across pure `domain/` and `artagon_eval_core.ports`. Map exceptions at `shell/` or adapter edges to the closed 11-variant `EvalError` ADT (`GateRejectedError`, `SchemaUsageError`, `CredentialUnavailableError`, `BillingGuardError`, `IsolationTamperError`, `VerifierCassetteError`, `QuotaCensoredError`, `MultiplexerError`, `CliUsageError`, `SplitDataError`, `AdapterUnavailableError`), projected 1-to-1 onto `NormativeExitCode` (`0, 1, 2..8, 64, 65, 69`) through `emit_cli_result(...)` in `artagon_eval_core.cli.app`.

## Harness Profiles and Config Externalization

- Externalize per-harness names (`claude`, `codex`, `agy`, `copilot`, `grok`, `kimi`), dotfiles, env var keys, CLI flags, telemetry filenames, and multiplexer identifiers into frozen `HarnessProfile` models backed by `packages/artagon-eval-core/src/artagon_eval_core/data/harnesses/*.yaml`.
- Centralize shared trial directory layouts and limits in frozen `TrialLayoutConfig` and `RuntimeLimitsConfig`.
- Keep mechanical `ast-grep` rules green under `sgconfig.yml`:
  - Hard `error` gates: `py_rule_config_profile_must_be_frozen`, `py_rule_settings_require_frozen_forbid`, `py_rule_no_builder_in_domain_model_field`, `no-dict-str-any-in-domain`, `no-mutable-module-globals`, `no-silent-except`, `no-sys-path-mutation`, `static-redacted-literal-const-only`.
  - Burn-down `warning` gates (promote to `error` as existing hits externalize): `ase_rule_no_hardcoded_harness_paths`, `ase_rule_no_inline_harness_branch`, `ase_rule_no_hardcoded_harness_env_keys`, `py_rule_no_os_environ_outside_boundary`, `py_rule_no_raw_reason_code_literal`.

## Prior-Art First and Architectural Boundaries

- **`Expression` (`expression[pydantic] >= 6.0.1, < 7`) + `rpds-py`:** Sole FP primitive and persistent hash-trie layer.
- **`agentskills.io` `skills-ref`:** Sole Tier-0 `SKILL.md` parser/validator, isolated strictly inside `artagon_eval_skills.spec_adapter`.
- **`pluggy` + lazy `importlib.metadata`:** Decoupled adapter discovery across `packages/artagon-eval-{waza,dspy,skillopt,evoskill,skillspec,observability}` (zero cross-adapter imports, zero startup import cost; missing adapters fail closed with `exit 69`).
- **`structlog` + `detect-secrets` (`SecretVault`):** Mandatory scrubbed stderr logging pipeline.
- **DSPy / GEPA pins (`packages/artagon-eval-dspy`):** Pin `dspy>=3.5.0,<3.6` and `gepa>=0.1.4,<0.2`; subscription-only engines and `QuarantinedOptimizerCorpus` holdout quarantine override generic API-key examples.
- **ADR-0012 hot-path shims (`artagon_eval_core.shims.*`):** Invoked with `python -P -s -m`; restricted strictly to Python stdlib plus optional `msgspec`, while preserving `@dataclass(frozen=True, slots=True)` immutability, strict typing, zero `# type: ignore`, and `CC <= 8`.
- **Thirteen `import-linter` contracts (`pyproject.toml`):** Preserve FCIS layers, pure domain, hot-path shims, core/adapter isolation, adapter mutual independence, `skills-ref` isolation, `artagon-agent-gen` FCIS/cold-start boundaries, and bidirectional sibling isolation between `artagon-agent-gen` and `artagon-eval-*`.
- **Public CLI preservation:** Preserve `harness-eval`, `skill-eval`, `skill-lint`, and `agent-gen` commands, flags, JSON schemas, and exit-code mappings unless an approved OpenSpec change updates them.
