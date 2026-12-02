"""Packaged catalog loader: harness capability YAML, providers seed, keychain services, schemas.

Every resource is read through `importlib.resources` from `artagon_eval_core.data`; no host or
sibling-repository path is consulted.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from importlib import resources
from typing import Final, Literal

import yaml
from expression import NOTHING, Error, Ok, Option
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version
from pydantic import Field, ValidationError
from rpds import HashTrieMap

from artagon_eval_core.domain.capability import HarnessCapability
from artagon_eval_core.domain.errors import EvalError, EvalResult, SchemaUsageError
from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.primitives import (
    CatalogHarnessName,
    NonEmptyStr,
    static_redacted_literal,
)
from artagon_eval_core.domain.types import FrozenModel, JsonValue, PersistentMap
from artagon_eval_core.shell.cassette_io import (
    dig,
    is_mapping,
    json_loads,
    parse_json_text,
    thaw_json,
)

__all__ = [
    "CATALOG_HARNESS_NAMES",
    "EvalTokenEntry",
    "KeychainServices",
    "ProviderSeed",
    "ProvidersSeed",
    "apply_version_overlays",
    "load_all_capabilities",
    "load_capability",
    "load_keychain_services",
    "load_providers_seed",
    "load_schema",
]

CATALOG_HARNESS_NAMES: Final[tuple[CatalogHarnessName, ...]] = (
    "agy",
    "claude",
    "codex",
    "copilot",
    "grok",
)
_DATA_PACKAGE: Final[str] = "artagon_eval_core.data"
_SCHEMA_NAME_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_SEED_KEYS: Final[tuple[str, ...]] = (
    "models",
    "aliases",
    "efforts",
    "context_suffixes",
    "ntm_models_table",
    "ntm_default_key",
)


def _yaml_load(text: str, decoder: Callable[[str], object] = yaml.safe_load) -> object:
    return decoder(text)


def _empty_str_map() -> HashTrieMap[str, str]:
    return HashTrieMap()


class ProviderSeed(FrozenModel):
    """Model, alias, and effort seed of one provider from the packaged `providers.json`."""

    models: tuple[str, ...] = ()
    aliases: PersistentMap[str, str] = Field(default_factory=_empty_str_map)
    efforts: tuple[str, ...] = ()
    context_suffixes: tuple[str, ...] = ()
    ntm_models_table: NullableOption[NonEmptyStr] = NOTHING
    ntm_default_key: NullableOption[NonEmptyStr] = NOTHING
    default_model: NullableOption[NonEmptyStr] = NOTHING


class ProvidersSeed(FrozenModel):
    providers: PersistentMap[str, ProviderSeed]


class EvalTokenEntry(FrozenModel):
    service: NonEmptyStr
    aliases: tuple[NonEmptyStr, ...] = ()
    exclude_from_load_api_keys: bool = True


class KeychainServices(FrozenModel):
    """Keychain service catalog; it holds service and variable names only, never values."""

    schema_version: Literal["artagon-keychain-services/v1"]
    env_to_service: PersistentMap[str, str]
    service_aliases: PersistentMap[str, tuple[str, ...]]
    load_api_keys: tuple[str, ...]
    metered_harness_services: tuple[str, ...]
    eval_subscription_tokens: PersistentMap[str, EvalTokenEntry]


def _usage(reason_code: str) -> EvalError:
    return SchemaUsageError(
        reason_code=reason_code,
        message=static_redacted_literal("Packaged catalog data is missing or invalid"),
    )


def _read_packaged(*parts: str) -> EvalResult[str]:
    try:
        return Ok(resources.files(_DATA_PACKAGE).joinpath(*parts).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ModuleNotFoundError):
        return Error(_usage("packaged_data_missing"))


def _parse_mapping(text: str, reason_code: str) -> EvalResult[Mapping[object, object]]:
    try:
        raw = _yaml_load(text)
    except (yaml.YAMLError, RecursionError):
        return Error(_usage(reason_code))
    return Ok(raw) if is_mapping(raw) else Error(_usage(reason_code))


def _validate[M: FrozenModel](model: type[M], doc: object, reason_code: str) -> EvalResult[M]:
    try:
        return Ok(model.model_validate_json(json.dumps(thaw_json(doc))))
    except (ValidationError, TypeError, ValueError):
        return Error(_usage(reason_code))


def _regex_compiles(pattern: Option[str]) -> bool:
    try:
        _ = pattern.map(lambda raw: re.compile(raw))
    except (re.error, RecursionError):
        return False
    return True


def _specifier(raw: str) -> EvalResult[SpecifierSet]:
    try:
        return Ok(SpecifierSet(raw))
    except InvalidSpecifier:
        return Error(_usage("invalid_version_specifier"))


def _semantic_checks(capability: HarnessCapability) -> EvalResult[HarnessCapability]:
    patterns = (
        capability.auth.banned_model_regex,
        capability.headless.skip_effort_when_model_matches,
    )
    if not all(_regex_compiles(pattern) for pattern in patterns):
        return Error(_usage("invalid_capability_regex"))
    if any(_specifier(overlay.specifier).is_error() for overlay in capability.version_overlays):
        return Error(_usage("invalid_version_specifier"))
    return Ok(capability)


def _validate_capability(doc: object) -> EvalResult[HarnessCapability]:
    return _validate(HarnessCapability, doc, "invalid_capability_manifest").bind(_semantic_checks)


def _merge(base: object, over: object) -> object:
    """Deep-merge mappings; any other value (including a list) replaces the base wholesale."""
    if not (is_mapping(base) and is_mapping(over)):
        return thaw_json(over)
    merged: dict[str, object] = {str(key): thaw_json(item) for key, item in base.items()}
    for key, item in over.items():
        merged[str(key)] = _merge(merged.get(str(key)), item)
    return merged


def _matches(specifier: str, version: Version) -> bool:
    return (
        _specifier(specifier)
        .map(lambda spec: spec.contains(version, prereleases=True))
        .default_value(False)
    )


def apply_version_overlays(
    base: HarnessCapability, cli_version: str
) -> EvalResult[HarnessCapability]:
    """Merge every overlay whose SemVer specifier contains `cli_version`, in declared order."""
    if not base.version_overlays:
        return Ok(base)
    try:
        version = Version(cli_version.strip().lstrip("v"))
    except InvalidVersion:
        return Error(_usage("invalid_cli_version"))
    matched = tuple(o for o in base.version_overlays if _matches(o.specifier, version))
    if not matched:
        return Ok(base)
    doc = json_loads(base.model_dump_json())
    for overlay in matched:
        doc = _merge(doc, overlay.overrides)
    return _validate_capability(doc)


def _check_name(capability: HarnessCapability, name: str) -> EvalResult[HarnessCapability]:
    if capability.harness != name:
        return Error(_usage("capability_harness_mismatch"))
    return Ok(capability)


def load_capability(
    harness: str, *, cli_version: Option[str] = NOTHING
) -> EvalResult[HarnessCapability]:
    """Load one packaged harness manifest and apply the overlays for `cli_version`."""
    name = harness.strip().lower()
    if name not in CATALOG_HARNESS_NAMES:
        return Error(_usage("unknown_harness"))
    base = (
        _read_packaged("harnesses", f"{name}.yaml")
        .bind(lambda text: _parse_mapping(text, "invalid_capability_yaml"))
        .bind(_validate_capability)
        .bind(lambda capability: _check_name(capability, name))
    )
    return cli_version.map(
        lambda version: base.bind(lambda capability: apply_version_overlays(capability, version))
    ).default_value(base)


def load_all_capabilities(
    *, campaign_only: bool = False
) -> EvalResult[PersistentMap[str, HarnessCapability]]:
    """Load all packaged manifests; `campaign_only` keeps `campaign_v1_supported` ones."""
    loaded: dict[str, HarnessCapability] = {}
    for name in CATALOG_HARNESS_NAMES:
        match load_capability(name):
            case Ok(capability):
                if capability.campaign_v1_supported or not campaign_only:
                    loaded[name] = capability
            case Error(err):
                return Error(err)
    return Ok(HashTrieMap(loaded))


def _provider_subset(raw: object) -> dict[str, object]:
    subset: dict[str, object] = {
        key: raw[key] for key in _SEED_KEYS if is_mapping(raw) and key in raw
    }
    hint = dig(raw, ("key_rules", "agyx", "default_model"))
    return {**subset, "default_model": hint} if isinstance(hint, str) else subset


def load_providers_seed() -> EvalResult[ProvidersSeed]:
    """Load the model/alias/effort seed subset of every provider in `providers.json`."""

    def build(doc: Mapping[object, object]) -> EvalResult[ProvidersSeed]:
        providers = doc.get("providers")
        if not is_mapping(providers):
            return Error(_usage("invalid_providers_seed"))
        subset = {str(name): _provider_subset(raw) for name, raw in providers.items()}
        return _validate(ProvidersSeed, {"providers": subset}, "invalid_providers_seed")

    return (
        _read_packaged("providers.json")
        .bind(lambda text: _parse_mapping(text, "invalid_providers_seed"))
        .bind(build)
    )


def load_keychain_services() -> EvalResult[KeychainServices]:
    """Load the packaged keychain service-name catalog (`keychain-services.json`)."""
    return (
        _read_packaged("keychain-services.json")
        .bind(lambda text: _parse_mapping(text, "invalid_keychain_services"))
        .bind(lambda doc: _validate(KeychainServices, doc, "invalid_keychain_services"))
    )


def load_schema(name: str) -> EvalResult[JsonValue]:
    """Load `data/schemas/<name>.schema.json`; `name` is an allowlisted kebab-case token."""
    if _SCHEMA_NAME_RE.fullmatch(name) is None:
        return Error(_usage("invalid_schema_name"))
    return _read_packaged("schemas", f"{name}.schema.json").bind(parse_json_text)
