"""Shared offline Draft-07 / Draft-2020-12 provider JSON Schema validator helper for tests."""

from __future__ import annotations

import json
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any, Final, cast
from urllib.parse import urlsplit

import jsonschema
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT7, DRAFT202012

PACKAGE_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
SCHEMAS_DIR: Final[Path] = (
    PACKAGE_ROOT / "src" / "artagon_agent_gen" / "data" / "schemas" / "providers"
)
_SCHEMA_BASE_URI: Final[str] = "https://schemas.artagon.invalid/"


def _draft_for_schema(doc: Mapping[str, Any]) -> tuple[type[Any], Any]:
    uri = str(doc.get("$schema", ""))
    if "draft-07" in uri:
        return jsonschema.Draft7Validator, DRAFT7
    return jsonschema.Draft202012Validator, DRAFT202012


@lru_cache(maxsize=1)
def build_schema_registry() -> Registry[Any]:
    resources: list[tuple[str, Resource[Any]]] = []
    for path in sorted(SCHEMAS_DIR.rglob("*.schema.json")):
        rel = path.relative_to(SCHEMAS_DIR).as_posix()
        doc = cast("dict[str, Any]", json.loads(path.read_text(encoding="utf-8")))
        _, spec = _draft_for_schema(doc)
        uri = f"{_SCHEMA_BASE_URI}{rel}"
        res = Resource.from_contents(doc, default_specification=spec)
        resources.append((uri, res))
        if isinstance(doc.get("$id"), str):
            resources.append((doc["$id"], res))
    return Registry().with_resources(resources)


def _is_valid_uri(value: object) -> bool:
    if not isinstance(value, str) or not value:
        return False
    if any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in value):
        return False
    parsed = urlsplit(value)
    return bool(parsed.scheme) and bool(parsed.netloc or parsed.path)


@lru_cache(maxsize=2)
def build_format_checker(validator_cls: type[Any]) -> jsonschema.FormatChecker:
    checker = jsonschema.FormatChecker(formats=validator_cls.FORMAT_CHECKER.checkers.keys())
    for name, (func, raises) in validator_cls.FORMAT_CHECKER.checkers.items():
        checker.checks(name, raises)(func)
    checker.checks("uri")(_is_valid_uri)
    return checker


@lru_cache(maxsize=64)
def load_validator(rel_schema_path: str) -> Any:
    path = SCHEMAS_DIR / rel_schema_path
    doc = cast("dict[str, Any]", json.loads(path.read_text(encoding="utf-8")))
    validator_cls, _ = _draft_for_schema(doc)
    validator_cls.check_schema(doc)
    effective = dict(doc)
    effective.setdefault("$id", f"{_SCHEMA_BASE_URI}{rel_schema_path}")
    return validator_cls(
        effective,
        registry=build_schema_registry(),
        format_checker=build_format_checker(validator_cls),
    )


def validate_instance(instance: object, rel_schema_path: str, label: str) -> None:
    validator = load_validator(rel_schema_path)
    errors = sorted(validator.iter_errors(instance), key=lambda e: list(e.path))
    if errors:
        formatted = "; ".join(
            f"{'/'.join(str(p) for p in err.path) or '<root>'}: {err.message}" for err in errors[:5]
        )
        raise AssertionError(f"{label} failed {rel_schema_path}: {formatted}")
