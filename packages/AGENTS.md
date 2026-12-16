# Workspace Packages Instructions (`packages/`)

Directory-scoped instructions for Codex sessions and PR reviews under `packages/`.

## Applicable Native Rules

Read and obey the externalized modular rules before editing Python modules under `packages/`:

- Generic Python rules:
  - [`py_rule_frozen_adts_and_types.md`](../.agents/rules/py_rule_frozen_adts_and_types.md)
  - [`py_rule_config_and_no_magic_strings.md`](../.agents/rules/py_rule_config_and_no_magic_strings.md)
  - [`py_rule_fcis_errors_and_cli.md`](../.agents/rules/py_rule_fcis_errors_and_cli.md)
  - [`py_rule_testing_and_quality_gates.md`](../.agents/rules/py_rule_testing_and_quality_gates.md)
- Project-specific (`artagon-skills-eval`) rules:
  - [`ase_rule_domain_contracts_and_shims.md`](../.agents/rules/ase_rule_domain_contracts_and_shims.md)
  - [`ase_rule_security_and_subscription.md`](../.agents/rules/ase_rule_security_and_subscription.md)

## Code Review Rules

### Frozen Models and Immutability

- Flag any domain record or `*Config`/`*Profile` class that omits `FrozenModel`, `FrozenBase`, `BaseSettings(frozen=True, extra="forbid")`, or `@dataclass(frozen=True, slots=True)`.
  Safe path: inherit `FrozenModel` and evolve via validated `.with_*()` methods backed by `_evolve(...)` rather than `model_copy(update=...)`.
- Flag any `*Builder` instance stored on a `FrozenModel` field, `AppContext`, or module global.
  Safe path: call `.build()` at the boundary and pass only the validated frozen product.

### Magic Strings and Environment Boundaries

- Flag new hardcoded harness names (`claude`, `codex`, `agy`, `copilot`, `grok`, `kimi`), dotfiles, telemetry filenames, env var keys, or raw `reason_code="..."` literals outside profile/parser modules.
  Safe path: externalize into `HarnessProfile`, `TrialLayoutConfig`, or a `ReasonCode` `StrEnum`.
- Flag `os.environ` / `os.getenv` reads outside `config.py`, `settings.py`, `bootstrap.py`, `cli/wiring*.py`, `cli/app.py`, or `shims/`.
  Safe path: parse once at the startup boundary and pass frozen config explicitly.

### Security, Holdout Quarantine, and Non-Silent Errors

- Flag any change that weakens metered-billing guards, `TestEvalCase` holdout quarantine, `O_NOFOLLOW` confinement, `SecretVault` / `RedactedStr` scrubbing, or silently swallows exceptions.
  Safe path: return typed `EvalResult` errors with scrubbed `RedactedStr` diagnostics via `emit_cli_result(...)`.
