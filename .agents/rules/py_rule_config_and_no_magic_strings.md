---
trigger: glob
globs: "**/*.py, *.py"
description: "Generic Python rules banning hardcoded magic strings and mandating frozen Config/Profile abstractions, validated Builder staging, and os.environ boundary confinement."
---

# Python Rule: Frozen Config/Profile Abstractions and Zero Hardcoded Magic Strings

Apply to all Python source modules across `domain/`, `shell/`, `runtime/`, `store/`, `cli/`, and adapters.

## Zero Hardcoded Magic Strings or Constants in Logic

- Do not hardcode external tool/provider names, dotfiles, config or telemetry filenames, directory layouts, environment variable names, CLI flags, schema versions, error `reason_code` literals, or byte/timeout limits inline in logic modules.
- Do not branch on raw external tool or provider name strings (`x == "tool_a"`); encode behavioral differences declaratively as typed fields on a frozen `*Profile` model.
- Define machine-readable error `reason_code` values in a typed `StrEnum`; never pass raw string literals to `reason_code=`.

## Single-Source Frozen `*Config` and `*Profile` Models

- Externalize per-target or per-integration paths, dotfiles, env var names, flags, and artifact filenames into frozen `*Profile` models loaded from declarative data files (YAML/JSON/TOML).
- Centralize shared runtime directory layouts, timeouts, and size/retry thresholds in frozen `*Config` models.
- Every `*Config` and `*Profile` class MUST be deeply immutable:
  - inherit a strict frozen Pydantic model (`FrozenModel` or `FrozenBase`), or
  - inherit `pydantic_settings.BaseSettings` with `SettingsConfigDict(frozen=True, extra="forbid")`, or
  - use `@dataclass(frozen=True, slots=True)` on Tier-0 stdlib-only hot paths.

## Validated `*Builder` Staging Pattern

- Assemble complex `*Config` or `*Profile` instances across multi-step overrides, layered overlays, or test fixtures using a dedicated `*Builder` class ending in `.build() -> Result[T, E]`.
- `.build()` MUST re-run strict validation and freeze all staged collections into immutable containers (`tuple`, `frozenset`, `PersistentMap`, `PersistentSet`).
- Builders are staging helpers only; never store a `*Builder` instance on a frozen model field, runtime context container (`AppContext`), or module-level global.

## Environment Boundary Confinement

- Restrict `os.environ` and `os.getenv` reads exclusively to startup and composition roots (`config.py`, `settings.py`, `bootstrap.py`, CLI wiring modules, or Tier-0 startup shims).
- Parse environment inputs once into frozen `*Config` / `*Profile` models and inject them explicitly downward via `AppContext` or typed ports.

## Narrow Exemptions

The no-magic-strings rule exempts:

- Docstrings, `__all__`, type annotations, and `Literal[...]` definitions.
- Compile-time constant strings passed to static redacted literal helpers.
- Standard library encodings and file modes (`"utf-8"`, `"rb"`, `"w"`).
- Human-facing CLI `help=` prose.
- Wire-format protocol JSON keys strictly localized inside dedicated parser or persistence serializer modules.
