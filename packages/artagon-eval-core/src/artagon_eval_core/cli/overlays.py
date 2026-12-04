"""Load immutable external-target configuration with deterministic precedence.

Keys are resource-relative paths. A higher layer replaces an entire value, never
recursively merges it. Loading is explicit and performs no import-time I/O.
"""

from __future__ import annotations

import json
import math
import os
import stat
from collections.abc import Callable, Mapping
from importlib.resources import files
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Final, Literal, TypeGuard

import msgspec
import yaml
from expression import Error, Ok
from pydantic import TypeAdapter, ValidationError
from rpds import HashTrieMap

from artagon_eval_core.domain.capability import HarnessCapability
from artagon_eval_core.domain.errors import (
    EvalResult,
    SchemaUsageError,
)
from artagon_eval_core.domain.model_spec import (
    ResolvedModelEffort,
    normalize_effort,
    parse_harness_spec,
    parse_optional_model_id,
)
from artagon_eval_core.domain.primitives import ArmId, CatalogHarnessName, static_redacted_literal
from artagon_eval_core.domain.protocol import DraftProtocol, ResolvedProtocol
from artagon_eval_core.domain.types import FrozenModel, JsonValue, PersistentMap
from artagon_eval_core.runtime.jcs import jcs_sha256

type OverlayLayer = Literal["packaged", "target", "cli", "operator_cache"]


class OverlayTarget(FrozenModel):
    """Paths selected for a single invocation."""

    repo_root: Path
    config_dir: Path | None = None
    skills_dir: Path | None = None
    work_dir: Path | None = None


class ResolvedOverlayConfig(FrozenModel):
    """Immutable resource values and the winning layer for each key."""

    values: PersistentMap[str, JsonValue]
    provenance: PersistentMap[str, OverlayLayer]


def _is_mapping(value: object) -> TypeGuard[Mapping[object, object]]:
    return isinstance(value, dict)


def _parse(
    text: str,
    name: str,
    load_json: Callable[[str], object] = json.loads,
    load_yaml: Callable[[str], object] = yaml.safe_load,
) -> object:
    value = load_json(text) if name.endswith(".json") else load_yaml(text)
    if not _is_mapping(value):
        msg = "configuration resource must be an object"
        raise ValueError(msg)
    return value


def _packaged() -> dict[str, object]:
    root = files("artagon_eval_core.data")
    result: dict[str, object] = {}
    for name in ("providers.json", "keychain-services.json"):
        result[name] = _parse(root.joinpath(name).read_text(encoding="utf-8"), name)
    for folder, suffix in (("harnesses", ".yaml"), ("schemas", ".schema.json")):
        for item in sorted(root.joinpath(folder).iterdir(), key=lambda entry: entry.name):
            if item.name.endswith(suffix) and item.is_file():
                name = f"{folder}/{item.name}"
                result[name] = _parse(item.read_text(encoding="utf-8"), name)
    return result


def _target_config(target: OverlayTarget) -> dict[str, object]:
    root = target.config_dir if target.config_dir is not None else target.repo_root / "configs"
    if root.is_symlink():
        msg = "config directory must be a real directory"
        raise ValueError(msg)
    if not root.exists() and target.config_dir is None:
        return {}
    if not root.is_dir():
        msg = "config directory is not a directory"
        raise ValueError(msg)
    result: dict[str, object] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and (path.name.endswith(".json") or path.name.endswith(".yaml")):
            name = path.relative_to(root).as_posix()
            result[name] = _parse(read_wire(path).decode("utf-8"), name)
    return result


def resolve_overlay_config(
    target: OverlayTarget,
    *,
    cli_overrides: Mapping[str, JsonValue] | None = None,
    operator_cache: Mapping[str, JsonValue] | None = None,
) -> ResolvedOverlayConfig:
    """Read resources and apply packaged, target, CLI, then operator cache layers."""
    values: dict[str, object] = {}
    provenance: dict[str, OverlayLayer] = {}
    layers: tuple[tuple[OverlayLayer, Mapping[str, object]], ...] = (
        ("packaged", _packaged()),
        ("target", _target_config(target)),
        ("cli", _wire_layer(cli_overrides)),
        ("operator_cache", _wire_layer(operator_cache)),
    )
    for layer, entries in layers:
        for key in sorted(entries):
            values[key] = entries[key]
            provenance[key] = layer
    # JSON-mode validation converts wire lists to tuples and nested maps to tries.
    return ResolvedOverlayConfig.model_validate_json(
        json.dumps({"values": values, "provenance": provenance}, allow_nan=False)
    )


def _wire_layer(
    layer: Mapping[str, JsonValue] | None,
    load_json: Callable[[bytes], dict[str, object]] = json.loads,
) -> Mapping[str, object]:
    if layer is None:
        return {}
    adapter = TypeAdapter(PersistentMap[str, JsonValue])
    validated = adapter.validate_python(layer, strict=True)
    for value in validated.values():
        _check_finite(value)
    return load_json(adapter.dump_json(validated))


def read_overlay_layer(
    source: Mapping[str, JsonValue] | Path | None,
) -> Mapping[str, JsonValue] | None:
    if not isinstance(source, Path):
        return source
    return TypeAdapter(PersistentMap[str, JsonValue]).validate_json(read_wire(source))


def _check_finite(value: JsonValue) -> None:
    if isinstance(value, float) and not math.isfinite(value):
        msg = "configuration values must be finite"
        raise ValueError(msg)
    if isinstance(value, tuple):
        for item in value:
            _check_finite(item)
    elif isinstance(value, Mapping):
        for item in value.values():
            _check_finite(item)


_MAX_CONFIG_BYTES: Final = 16 * 1024 * 1024
_JSON: Final[TypeAdapter[JsonValue]] = TypeAdapter(JsonValue)


def read_wire(path: Path) -> bytes:
    """Read bounded data without following the final component or blocking on FIFOs."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            msg = "expected a regular file"
            raise ValueError(msg)
        data = stream.read(_MAX_CONFIG_BYTES + 1)
    if len(data) > _MAX_CONFIG_BYTES:
        msg = "input exceeds the maximum size"
        raise ValueError(msg)
    return data


def _invalid_overlay(reason: str) -> SchemaUsageError:
    return SchemaUsageError(
        reason_code=reason, message=static_redacted_literal("Invalid configuration or protocol")
    )


def _mapping_value(value: JsonValue, key: str) -> JsonValue:
    return value.get(key) if isinstance(value, HashTrieMap) else None


def _seed_model(config: ResolvedOverlayConfig, harness: str) -> JsonValue:
    auth = _mapping_value(config.values.get(f"harnesses/{harness}.yaml"), "auth")
    if isinstance(default := _mapping_value(auth, "default_model"), str):
        return default
    providers = _mapping_value(config.values.get("providers.json"), "providers")
    models = _mapping_value(_mapping_value(providers, harness), "models")
    return models[0] if isinstance(models, tuple) and models else None


def model_fallbacks(
    draft: DraftProtocol,
    config: ResolvedOverlayConfig,
) -> PersistentMap[str, ResolvedModelEffort]:
    candidates: list[tuple[str, ResolvedModelEffort]] = []
    for arm in draft.arms:
        model = _seed_model(config, arm.harness)
        if isinstance(model, str) and isinstance(parsed := parse_optional_model_id(model), Ok):
            candidates.append(
                (
                    arm.arm_id,
                    ResolvedModelEffort(
                        harness=arm.harness,
                        model=parsed.ok,
                        model_source="providers_seed",
                        effort_source="cli_default",
                    ),
                )
            )
    return HashTrieMap(candidates)


def override_arm(draft: DraftProtocol, raw: str) -> EvalResult[DraftProtocol]:
    if "=" in raw:
        arm_id, _, args = raw.partition("=")
        model, _, effort = args.partition("@")
        return parse_optional_model_id(model).bind(
            lambda parsed: normalize_effort(effort).bind(
                lambda level: draft.with_arm_override(ArmId(arm_id), model=parsed, effort=level)
            )
        )
    return parse_harness_spec(raw).bind(
        lambda parsed: _override_harness(draft, parsed.harness, parsed.model, parsed.effort)
    )


def _override_harness(
    draft: DraftProtocol,
    harness: str,
    model: object,
    effort: object,
) -> EvalResult[DraftProtocol]:
    arms = tuple(arm for arm in draft.arms if arm.harness == harness)
    if len(arms) != 1:
        return Error(_invalid_overlay("ambiguous_arm_override"))
    return draft.with_arm_override(arms[0].arm_id, model=model, effort=effort)


def protocol_digest(resolved: ResolvedProtocol) -> EvalResult[str]:
    try:
        return jcs_sha256(_JSON.validate_json(resolved.model_dump_json()))
    except ValidationError:
        return Error(_invalid_overlay("invalid_manifest_digest_input"))


def load_capability(
    name: CatalogHarnessName,
    load_yaml: Callable[[bytes], object] = yaml.safe_load,
) -> EvalResult[HarnessCapability]:
    try:
        raw = load_yaml(
            files("artagon_eval_core.data").joinpath("harnesses", f"{name}.yaml").read_bytes()
        )
        return Ok(HarnessCapability.model_validate_json(msgspec.json.encode(raw)))
    except (OSError, ValueError, TypeError, ValidationError, yaml.YAMLError):
        return Error(_invalid_overlay("invalid_harness_capability"))


def load_model[T: FrozenModel](path: Path, model: type[T]) -> EvalResult[T]:
    try:
        raw = read_wire(path)
        if path.suffix.lower() in (".yaml", ".yml"):
            load_yaml: Callable[[bytes], object] = yaml.safe_load
            raw = msgspec.json.encode(load_yaml(raw))
        return Ok(model.model_validate_json(raw))
    except (OSError, ValidationError, ValueError, TypeError, RecursionError, yaml.YAMLError):
        return Error(_invalid_overlay("invalid_input_file"))


def write_private(path: Path, contents: bytes) -> EvalResult[None]:
    """Replace a destination atomically using a private file in the same directory."""
    temporary: Path | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            _ = stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
        _ = temporary.replace(path)
    except OSError:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        return Error(_invalid_overlay("output_write_failed"))
    return Ok(None)
