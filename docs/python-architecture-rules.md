# Python Architecture Rules (`artagon-skills-eval`)

This document harmonizes the shared Artagon four-pillar Python `3.12+` architecture standard (originating from `artagon-scripts/tools/agent-gen/`) with the stricter functional workspace contract enforced in `artagon-skills-eval`.
All existing ADRs ([`docs/adr/`](adr/)) and all six `import-linter` boundary contracts in [`pyproject.toml`](../pyproject.toml) remain authoritative and unchanged.

## Scope & Precedence

- **Mandatory scope:** Apply all four pillars to every workspace member under `packages/*/src/` (`artagon-eval-core`, `artagon-eval-skills`, and all six `Pluggy` integration adapters) as well as root `src/`.
- **Workspace precedence:** Where `artagon-skills-eval` standardizes stricter functional mechanisms (`FrozenModel`, `rpds-py` `PersistentMap`/`PersistentSet`, `Expression` `Option`/`Result`/`Either`/`NullableOption`, capability-sealed `RedactedStr`, `structlog` stderr via `SecretVault`, and McCabe `<= 8`), those rules take precedence over lighter-weight defaults in `artagon-scripts`.
- **Hot-path shims exception (ADR-0012):** `artagon_eval_core.shims.*` (invoked with `python -P -s -m`) must stay restricted to the Python stdlib plus optional `msgspec` (enforced by `import-linter`), while still enforcing immutability, strict typing, zero `# type: ignore`, and complexity budgets.
- **Public API & CLI preservation:** Preserve existing CLI commands, flags, `harness-eval-envelope/v1` JSON schemas, and `NormativeExitCode` mappings unless an approved OpenSpec change explicitly updates them.

---

## Pillar 1: Algebraic Data Types (Pydantic v2 + `Expression` + `rpds-py`)

Every module starts with `from __future__ import annotations`.

### 1.1 Strict Frozen Models (`FrozenModel`)

- Inherit every domain record from `FrozenModel` ([`artagon_eval_core/domain/types.py`](../packages/artagon-eval-core/src/artagon_eval_core/domain/types.py)):
  `ConfigDict(frozen=True, extra="forbid", strict=True, validate_default=True, populate_by_name=True, arbitrary_types_allowed=False)`.
- Never call `model_copy(update=...)` on domain models. Evolve immutable state only through validated `.with_*()` methods backed by `_evolve(...)` (which re-runs `model_validate` under `strict=True`).

### 1.2 Immutable Collections (Zero `Any` in `domain/`)

- Use `tuple[T, ...]`, `frozenset[T]`, `PersistentMap[K, V]` (`rpds.HashTrieMap`), `PersistentSet[T]` (`rpds.HashTrieSet`), and closed recursive `JsonValue` (`JsonScalar | tuple[JsonValue, ...] | PersistentMap[str, JsonValue]`).
- Attach typed zero-cost factories (`Field(default_factory=empty_persistent_map)` / `empty_persistent_set`).
- Never use `list`, `dict`, `set`, `Any`, `dict[str, Any]`, or `cast(...)` in `domain/` or on `FrozenModel` fields (enforced by `basedpyright`, `mypy`, and `rules/python/no-dict-str-any-in-domain.yml`).

### 1.3 Nominal Newtypes, Discriminated Unions & Typestates

- Constrain primitives with `Annotated[..., Field(...), AfterValidator(...)]` and nominal `NewType` IDs (`CampaignId`, `TrialId`, `ArmId`, `TaskId`, `SafeId`, `SkillId`, `Sha256Hex`, `RelativeRepoPath`, `ConfinedScratchPath`, capability-sealed `RedactedStr`).
- Model closed sum types with PEP 695 `type` aliases, `Literal` discriminators (`kind`/`mode`), `Field(discriminator=...)`, and `@model_validator(mode="after")` cross-field invariants (for example, `EvalError`, `SubscriptionAuth | ApiKeyAuth`, `GateAccepted | GateRejected | GateBlocked`), or `Expression` `@final @case` `TaggedUnion` (`Either[L, R]`).
- Use `Expression` (`expression[pydantic] >= 6.0.1, < 7`) for `Option[T]`, `NullableOption[T]`, and `EvalResult[T] = Result[T, EvalError]`; never hand-roll monads.
- Dispatch over closed sum types and enums with exhaustive `match`/`case` ending in `typing.assert_never(...)` (verified in [`map_error_to_exit_code`](../packages/artagon-eval-core/src/artagon_eval_core/domain/errors.py)). Never write catch-all `case _:` branches on closed ADTs.

---

## Pillar 2: PEP 695 Generic Protocols & Lightweight Immutable Value Objects

- **Structural Effect Ports & Contracts:** Isolate all side effects and pluggable interfaces behind `Protocol` definitions (using PEP 695 generic syntax `[T: FrozenModel]` whenever parameterized, matching `artagon-scripts/tools/agent-gen/`'s `TargetCompiler[MetaT: AgentModel]` and `artagon-skills-eval`'s seven ports in [`artagon_eval_core/ports/effects.py`](../packages/artagon-eval-core/src/artagon_eval_core/ports/effects.py)). Concrete adapters and in-memory test fakes satisfy protocols structurally without inheritance.
- **Lightweight Internal Envelopes:** Use `@dataclass(frozen=True, slots=True)` for non-serialized runtime envelopes and per-invocation dependency containers (such as `AppContext` in [`artagon_eval_core/cli/app.py`](../packages/artagon-eval-core/src/artagon_eval_core/cli/app.py)). Never store mutable state in module-level globals (`rules/python/no-mutable-module-globals.yml`).
- **Rule of thumb:** Use `FrozenModel` for validated domain records, schemas, and serialized envelopes (`OkEnvelope[T]`, `ErrEnvelope`); use `@dataclass(frozen=True, slots=True)` for internal wiring/context envelopes; use `Protocol` for ports and pluggable backends.

---

## Pillar 3: Typer + Rich CLI Shell

Every CLI entrypoint (`harness-eval`, `skill-eval`, `skill-lint`) follows the shared Typer shell contract plus `artagon-skills-eval`'s zero-silent-failure diagnostics:

- **App construction:** Instantiate `typer.Typer(name=..., help=..., add_completion=False, no_args_is_help=True)` and inject per-invocation `AppContext` through `typer.Context.obj` (zero module globals).
- **Typed parameters:** Declare arguments and options with `Annotated[T, typer.Argument(...)]` and `Annotated[T, typer.Option(...)]`.
- **Dual output separation (`OutputFormat = Literal["json", "text"]`):**
  - **`json` mode:** Bypass Rich completely and write deterministic JSON directly to `sys.stdout` (via `OkEnvelope`/`ErrEnvelope` `.model_dump_json(indent=2) + "\n"` or `json.dumps(..., indent=2, sort_keys=True) + "\n"`), never mixing ANSI escape sequences or soft wrapping into JSON output.
  - **`text` mode:** Use Rich `Console()` and `Table` for human-readable `stdout` summaries when rendering tabular reports, and keep diagnostics on `stderr`.
- **Single CLI-boundary error handler & zero silent failures:**
  - Pure `domain/` and `ports/` return `EvalResult[T]` and never call `sys.exit()` or raise untyped exceptions across layers.
  - Thin CLI boundaries call one centralized emitter (`emit_cli_result(...)` in [`artagon_eval_core/cli/app.py`](../packages/artagon-eval-core/src/artagon_eval_core/cli/app.py)) that logs `RedactedStr` diagnostics (`reason_code`, `exit_code`, `error`, `log_paths`) to `stderr` via `structlog` + `SecretVault`, writes `ErrEnvelope` to `stdout` in JSON mode, projects `EvalError` 1-to-1 onto `NormativeExitCode` via exhaustive `match`/`assert_never`, and terminates via `raise typer.Exit(code=code)`.

---

## Pillar 4: Static Quality Enforcement & Testing

All mechanical gates are configured in [`pyproject.toml`](../pyproject.toml) and [`sgconfig.yml`](../sgconfig.yml):

| Gate | Workspace Requirement | Command |
| --- | --- | --- |
| **Ruff** | `E, F, I, B, UP, SIM, RUF, C90, PT, RET, ARG, BLE, TRY, T20, S` (`ignore = ["E501"]`), McCabe `max-complexity = 8` (hard cap `<= 10`). | `uv run --frozen ruff check` |
| **Radon** | Zero Grade-C or worse functions (`CC > 10`) under `packages/*/src`. | `uv run --frozen radon cc -n C packages/*/src` |
| **mypy** | `strict = true`, `plugins = ["pydantic.mypy"]`, `warn_unreachable = true`, `exhaustive-match`, `disallow_any_explicit = true` on `domain.*`, **zero `# type: ignore` in `src/`**. | `uv run --frozen mypy` |
| **basedpyright** | `typeCheckingMode = "strict"`, `reportAny = "error"`, `reportExplicitAny = "error"`, `reportUnusedCallResult = "error"`, `reportUnnecessaryComparison = "error"`, `reportMatchNotExhaustive = "error"`. | `uv run --frozen basedpyright` |
| **Architecture & AST** | All 6 `import-linter` contracts and all `ast-grep` rules + snapshots pass. | `uv run --frozen lint-imports && ast-grep test --config sgconfig.yml && ast-grep scan --config sgconfig.yml` |
| **pytest + Hypothesis** | Unit, property (`@pytest.mark.property`, profiles `dev`/`ci`/`thorough` in [`tests/conftest.py`](../tests/conftest.py)), and negative compile-time typing tests ([`tests/typing/test_negative_typing.py`](../tests/typing/test_negative_typing.py)) pass with `--fail-on-skip`. | `uv run --frozen pytest -q && uv run --frozen pytest -m property --fail-on-skip -q` |

---

## Cross-Repository Reference Mapping

When porting or sharing patterns between `artagon-scripts` (`tools/agent-gen/`) and `artagon-skills-eval`, map constructs 1-to-1:

| Concept | `artagon-scripts` (`tools/agent-gen/`) | `artagon-skills-eval` |
| --- | --- | --- |
| Frozen model base | `AgentModel` (`frozen=True, extra="forbid"`) | `FrozenModel` (`+ strict=True, validate_default=True, _evolve()`) |
| Immutable mapping | `FrozenMap[K, V]` (`MappingProxyType` + `deep_freeze`/`deep_thaw`) | `PersistentMap[K, V]` (`rpds.HashTrieMap`) |
| Fallible returns | Typed `AgentGenError` subclass -> CLI boundary `typer.Exit` | `EvalResult[T] = Result[T, EvalError]` -> `emit_cli_result` -> `typer.Exit` |
| Generic interfaces | `class TargetCompiler[MetaT: AgentModel](Protocol)` | Typed Effect `Protocol` ports (`artagon_eval_core.ports`) + Pluggy hookspecs |
| Internal envelopes | `@dataclass(frozen=True, slots=True)` (`CompileContext`, `CompileResult`, `GeneratedArtifact`) | `@dataclass(frozen=True, slots=True)` (`AppContext`) |
| Complexity budget | Ruff `C90` `<= 10`, `radon cc -n C` empty | Ruff `C90` `<= 8`, `radon cc -n C` empty |
