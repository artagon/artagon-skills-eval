"""Layered model/effort resolution: explicit, env, NTM config, Codex cache, seed, CLI default."""

from __future__ import annotations

import re
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Final

from expression import NOTHING, Error, Ok, Option, Some

from artagon_eval_core.domain.capability import HarnessCapability
from artagon_eval_core.domain.errors import EvalError, EvalResult, SchemaUsageError
from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.model_spec import (
    EffortSource,
    ModelSource,
    ParsedHarnessSpec,
    ResolvedModelEffort,
    fold_effort_into_model,
    is_model_sentinel,
    normalize_effort,
    parse_optional_model_id,
)
from artagon_eval_core.domain.primitives import (
    CatalogHarnessName,
    EffortLevel,
    static_redacted_literal,
)
from artagon_eval_core.ports.effects import FilesystemPort
from artagon_eval_core.shell.cassette_io import dig, is_mapping, is_sequence, json_loads
from artagon_eval_core.shell.catalog_loader import ProviderSeed, ProvidersSeed

__all__ = [
    "HostModelSources",
    "default_host_sources",
    "resolve_harness_spec",
    "resolve_model_effort",
    "resolve_provider_alias",
    "validate_model_for_capability",
]

_MAX_HOST_CONFIG_BYTES: Final[int] = 1_048_576
_SUFFIX_RE: Final[re.Pattern[str]] = re.compile(r"(?P<base>.+)\[(?P<suffix>[^\[\]]+)\]")
_NO_TABLE: Final[Mapping[object, object]] = MappingProxyType({})

type _Tagged = tuple[str, ModelSource]


@dataclass(frozen=True, slots=True)
class HostModelSources:
    """Operator-local inputs: the environment plus two optional cache paths (never required)."""

    env: Mapping[str, str]
    ntm_config_path: Path | None = None
    codex_cache_path: Path | None = None


@dataclass(frozen=True, slots=True)
class _Ctx:
    harness: CatalogHarnessName
    seed: ProviderSeed
    env: Mapping[str, str]
    ntm_models: Mapping[object, object]
    codex_cache: object


def _usage(reason_code: str) -> EvalError:
    return SchemaUsageError(
        reason_code=reason_code,
        message=static_redacted_literal("Model or effort resolution failed"),
    )


def default_host_sources(env: Mapping[str, str]) -> HostModelSources:
    """Derive the operator cache paths from `NTM_SWARM_BASE_CONFIG`, `CODEX_HOME`, and `HOME`."""
    home = env.get("HOME", "")
    ntm = env.get("NTM_SWARM_BASE_CONFIG") or (f"{home}/.config/ntm/config.toml" if home else "")
    codex_home = env.get("CODEX_HOME") or (f"{home}/.codex" if home else "")
    return HostModelSources(
        env=env,
        ntm_config_path=Path(ntm) if ntm else None,
        codex_cache_path=Path(codex_home) / "models_cache.json" if codex_home else None,
    )


def _toml_loads(text: str, decoder: Callable[[str], object] = tomllib.loads) -> object:
    return decoder(text)


def _read_doc(fs: FilesystemPort, path: Path | None, decoder: Callable[[str], object]) -> object:
    """Read one optional operator cache; an absent or unreadable cache is an empty layer."""
    if path is None:
        return None
    match fs.read_regular_utf8(path, max_bytes=_MAX_HOST_CONFIG_BYTES):
        case Ok(text):
            try:
                return decoder(text)
            except (ValueError, RecursionError):
                return None
        case Error(_):
            return None


def _clean(value: object) -> Option[str]:
    if isinstance(value, str) and not is_model_sentinel(value):
        return Some(value.strip())
    return NOTHING


def _lookup(table: object, token: str) -> Option[str]:
    if not is_mapping(table):
        return NOTHING
    return _clean(table.get(token)).or_else(_clean(table.get(token.lower())))


def _alias(ctx: _Ctx, token: str) -> Option[str]:
    ntm_table = ctx.seed.ntm_models_table.map(lambda name: ctx.ntm_models.get(name))
    return _lookup(ntm_table.default_value(None), token).or_else(_lookup(ctx.seed.aliases, token))


def _suffixed_alias(ctx: _Ctx, token: str) -> tuple[str, bool]:
    found = _SUFFIX_RE.fullmatch(token)
    if found is None or found["suffix"].lower() not in ctx.seed.context_suffixes:
        return token, False
    tail = f"[{found['suffix']}]"

    def with_tail(base: str) -> tuple[str, bool]:
        return (base if base.endswith(tail) else base + tail), True

    return _alias(ctx, found["base"]).map(with_tail).default_value((token, False))


def _resolve_alias(ctx: _Ctx, token: str) -> tuple[str, bool]:
    hit: Option[tuple[str, bool]] = _alias(ctx, token).map(lambda model: (model, True))
    return hit.default_with(lambda: _suffixed_alias(ctx, token))


def _tag(model: str, source: ModelSource) -> _Tagged:
    return model, source


def _explicit_layer(ctx: _Ctx, explicit: str | None) -> Option[_Tagged]:
    def tag(token: str) -> _Tagged:
        model, was_alias = _resolve_alias(ctx, token)
        return _tag(model, "explicit_alias" if was_alias else "explicit")

    return _clean(explicit).map(tag)


def _visible_slug(item: object) -> Option[str]:
    if not is_mapping(item) or item.get("visibility") == "hide" or item.get("hidden") is True:
        return NOTHING
    return _clean(item.get("slug"))


def _codex_cache_default(ctx: _Ctx) -> Option[str]:
    models = dig(ctx.codex_cache, ("models",))
    if not is_sequence(models):
        return NOTHING
    return next((slug for slug in map(_visible_slug, models) if slug.is_some()), NOTHING)


def _seed_default(seed: ProviderSeed) -> Option[str]:
    first = next((Some(m.strip()) for m in seed.models if not is_model_sentinel(m)), NOTHING)
    return seed.default_model.bind(_clean).or_else(first)


def _fallback_layers(ctx: _Ctx) -> Option[_Tagged]:
    env_name = f"HARNESS_EVAL_MODEL_{ctx.harness.upper()}"
    env = _clean(ctx.env.get(env_name)).map(lambda t: _tag(_resolve_alias(ctx, t)[0], "env"))
    ntm = ctx.seed.ntm_default_key.bind(lambda key: _clean(ctx.ntm_models.get(key))).map(
        lambda token: _tag(_resolve_alias(ctx, token)[0], "ntm_config")
    )
    codex = _codex_cache_default(ctx).map(lambda model: _tag(model, "codex_cache"))
    seed = _seed_default(ctx.seed).map(lambda model: _tag(model, "providers_seed"))
    return env.or_else(ntm).or_else(codex if ctx.harness == "codex" else NOTHING).or_else(seed)


def _resolve_effort(
    ctx: _Ctx, explicit: str | None
) -> EvalResult[tuple[NullableOption[EffortLevel], EffortSource]]:
    upper = ctx.harness.upper()
    candidates: tuple[tuple[str | None, EffortSource], ...] = (
        (explicit, "explicit"),
        (ctx.env.get(f"HARNESS_EVAL_EFFORT_{upper}"), "env"),
        (ctx.env.get("HARNESS_EVAL_EFFORT"), "env"),
    )
    for raw, source in candidates:
        parsed = normalize_effort(raw)
        if isinstance(parsed, Error):
            return Error(parsed.error)
        level = parsed.ok
        allowed = level.map(lambda lv: not ctx.seed.efforts or lv in ctx.seed.efforts)
        if not allowed.default_value(True):
            return Error(_usage("invalid_effort"))
        if level.is_some():
            return Ok((level, source))
    return Ok((NOTHING, "cli_default"))


def _context(
    harness: CatalogHarnessName, seed: ProvidersSeed, sources: HostModelSources, fs: FilesystemPort
) -> _Ctx:
    models = dig(_read_doc(fs, sources.ntm_config_path, _toml_loads), ("models",))
    cache_path = sources.codex_cache_path if harness == "codex" else None
    return _Ctx(
        harness=harness,
        seed=seed.providers.get(harness, ProviderSeed()),
        env=sources.env,
        ntm_models=models if is_mapping(models) else _NO_TABLE,
        codex_cache=_read_doc(fs, cache_path, json_loads),
    )


def resolve_provider_alias(
    harness: CatalogHarnessName,
    token: str,
    *,
    seed: ProvidersSeed,
    sources: HostModelSources,
    fs: FilesystemPort,
) -> tuple[str, bool]:
    """Return `(model, was_alias)`; an unknown token passes through unchanged."""
    return _resolve_alias(_context(harness, seed, sources, fs), token.strip())


def resolve_model_effort(
    harness: CatalogHarnessName,
    *,
    seed: ProvidersSeed,
    sources: HostModelSources,
    fs: FilesystemPort,
    explicit_model: str | None = None,
    explicit_effort: str | None = None,
    allow_cli_default: bool = True,
) -> EvalResult[ResolvedModelEffort]:
    """Resolve the runtime model and effort with their provenance sources."""
    ctx = _context(harness, seed, sources, fs)
    tagged = _explicit_layer(ctx, explicit_model).or_else(_fallback_layers(ctx))
    if tagged.is_none() and not allow_cli_default:
        return Error(_usage("unresolved_model"))
    raw_model, model_source = tagged.default_value(("", "cli_default"))

    def assemble(
        effort_pair: tuple[NullableOption[EffortLevel], EffortSource],
    ) -> EvalResult[ResolvedModelEffort]:
        effort, effort_source = effort_pair
        return (
            parse_optional_model_id(raw_model)
            .map(
                lambda parsed: fold_effort_into_model(
                    harness, parsed, effort, known_models=ctx.seed.models
                )
            )
            .map(
                lambda folded: ResolvedModelEffort(
                    harness=harness,
                    model=folded[0],
                    effort=folded[1],
                    model_source=model_source,
                    effort_source=effort_source,
                )
            )
        )

    return _resolve_effort(ctx, explicit_effort).bind(assemble)


def resolve_harness_spec(
    spec: ParsedHarnessSpec,
    *,
    seed: ProvidersSeed,
    sources: HostModelSources,
    fs: FilesystemPort,
    allow_cli_default: bool = True,
) -> EvalResult[ResolvedModelEffort]:
    """Resolve a parsed `harness[:model][@effort]` spec; an alias token acts as the model."""
    explicit = spec.model.map(str).or_else(spec.alias.map(str))
    return resolve_model_effort(
        spec.harness,
        seed=seed,
        sources=sources,
        fs=fs,
        explicit_model=explicit.default_value(None),
        explicit_effort=spec.effort.map(str).default_value(None),
        allow_cli_default=allow_cli_default,
    )


def validate_model_for_capability(capability: HarnessCapability, model: str) -> EvalResult[None]:
    """Reject a model that matches the manifest `banned_model_regex` (unanchored search)."""
    banned = capability.auth.banned_model_regex.map(
        lambda pattern: re.search(pattern, model) is not None
    )
    return Error(_usage("forbidden_model")) if banned.default_value(False) else Ok(None)
