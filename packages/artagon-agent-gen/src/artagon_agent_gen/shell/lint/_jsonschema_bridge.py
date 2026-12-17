"""Typed Protocol bridge over `jsonschema` avoiding untyped import-stub warnings."""

from __future__ import annotations

import importlib
from collections.abc import Callable, Iterable, Mapping
from typing import Protocol, cast
from urllib.parse import urlsplit

from referencing import Registry


class SchemaErrorLike(Protocol):
    """Protocol for a single jsonschema ValidationError instance."""

    @property
    def path(self) -> Iterable[object]: ...
    @property
    def message(self) -> str: ...


class FormatCheckerLike(Protocol):
    """Protocol for jsonschema.FormatChecker."""

    @property
    def checkers(self) -> Mapping[str, tuple[Callable[[object], bool], object]]: ...
    def checks(
        self,
        format_name: str,
        raises: object = (),
    ) -> Callable[[Callable[[object], bool]], Callable[[object], bool]]: ...


class ValidatorInstanceLike(Protocol):
    """Protocol for a constructed jsonschema validator."""

    def iter_errors(self, instance: object) -> Iterable[SchemaErrorLike]: ...


class ValidatorClassLike(Protocol):
    """Protocol for jsonschema.Draft202012Validator class."""

    FORMAT_CHECKER: FormatCheckerLike

    def check_schema(self, schema: Mapping[str, object]) -> None: ...
    def __call__(
        self,
        schema: Mapping[str, object],
        *,
        registry: Registry[object],
        format_checker: FormatCheckerLike,
    ) -> ValidatorInstanceLike: ...


class _FormatCheckerCtor(Protocol):
    def __call__(self, formats: Iterable[str] | None = None) -> FormatCheckerLike: ...


class _JsonSchemaModule(Protocol):
    Draft202012Validator: ValidatorClassLike
    FormatChecker: _FormatCheckerCtor
    SchemaError: type[Exception]


def _load_jsonschema_module() -> _JsonSchemaModule:
    return cast("_JsonSchemaModule", importlib.import_module("jsonschema"))


def get_draft202012_validator_cls() -> ValidatorClassLike:
    """Return Draft202012Validator typed via Protocol."""
    return _load_jsonschema_module().Draft202012Validator


def get_schema_error_exc_cls() -> type[Exception]:
    """Return jsonschema.SchemaError exception class."""
    return _load_jsonschema_module().SchemaError


def _is_valid_uri(value: object) -> bool:
    if not isinstance(value, str) or not value:
        return False
    if any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in value):
        return False
    parsed = urlsplit(value)
    return bool(parsed.scheme) and bool(parsed.netloc or parsed.path)


def build_offline_format_checker() -> FormatCheckerLike:
    """Build a Draft 2020-12 FormatChecker with strict offline URI validation."""
    mod = _load_jsonschema_module()
    base = mod.Draft202012Validator.FORMAT_CHECKER
    checker = mod.FormatChecker(formats=base.checkers.keys())
    for name, (func, raises) in base.checkers.items():
        _ = checker.checks(name, raises)(func)
    _ = checker.checks("uri")(_is_valid_uri)
    return checker


__all__ = [
    "FormatCheckerLike",
    "SchemaErrorLike",
    "ValidatorClassLike",
    "ValidatorInstanceLike",
    "build_offline_format_checker",
    "get_draft202012_validator_cls",
    "get_schema_error_exc_cls",
]
