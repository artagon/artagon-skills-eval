"""Tier-1/Tier-2 frozen Pydantic v2 base classes, bool guards, and canonical evolve()."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Self

from pydantic import (
    AliasChoices,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictFloat,
)
from pydantic.fields import FieldInfo


def _reject_bool(value: object) -> object:
    """Reject Python bool values (subclass of int) before integer/float validation."""
    if type(value) is bool:
        raise ValueError("Boolean value is not valid for numeric field")
    return value


type ExactInt = Annotated[int, BeforeValidator(_reject_bool)]
type FiniteFloat = Annotated[
    StrictFloat,
    BeforeValidator(_reject_bool),
    Field(allow_inf_nan=False),
]


def _extract_validation_aliases(val_alias: object) -> list[str]:
    if isinstance(val_alias, str) and val_alias:
        return [val_alias]
    if isinstance(val_alias, AliasChoices):
        return [item for item in val_alias.choices if isinstance(item, str) and item]
    return []


def _extract_string_aliases(alias: str | None, val_alias: object) -> tuple[str, ...]:
    found: list[str] = [alias] if isinstance(alias, str) and alias else []
    found.extend(_extract_validation_aliases(val_alias))
    return tuple(dict.fromkeys(found))


def _build_alias_owners(fields: Mapping[str, FieldInfo]) -> dict[str, set[str]]:
    alias_owners: dict[str, set[str]] = {}
    for field_name, info in fields.items():
        for alias in _extract_string_aliases(info.alias, info.validation_alias):
            if alias != field_name:
                alias_owners.setdefault(alias, set()).add(field_name)
    return alias_owners


def _resolve_update_key(
    key: str,
    fields: Mapping[str, FieldInfo],
    alias_owners: Mapping[str, set[str]],
) -> str:
    if key in fields:
        if key in alias_owners:
            raise ValueError("Ambiguous evolve key matches both field and alias")
        return key
    owners = alias_owners.get(key)
    if owners is None:
        raise ValueError("Unknown field passed to evolve()")
    if len(owners) > 1:
        raise ValueError("Ambiguous evolve alias shared by multiple fields")
    return next(iter(owners))


def _resolve_canonical_updates(
    cls: type[BaseModel],
    updates: Mapping[str, object],
) -> dict[str, object]:
    fields = cls.model_fields
    alias_owners = _build_alias_owners(fields)
    resolved: dict[str, object] = {}
    for key, value in updates.items():
        canonical = _resolve_update_key(key, fields, alias_owners)
        if canonical in resolved:
            raise ValueError("Duplicate canonical and alias key passed to evolve()")
        resolved[canonical] = value
    return resolved


class FrozenBase(BaseModel):
    """Boundary-tolerant frozen ADT for YAML, TOML, and frontmatter inputs.

    Accepts list -> tuple and str -> StrEnum while forbidding extras, validating defaults,
    revalidating nested instances, and preserving exact text bytes.
    """

    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        validate_default=True,
        revalidate_instances="always",
        arbitrary_types_allowed=False,
        validate_by_name=True,
        validate_by_alias=True,
        str_strip_whitespace=False,
    )

    def evolve(self, **updates: object) -> Self:
        """Return a revalidated evolved copy preserving model_fields_set.

        Contract:
        - Top-level keys accept canonical field names or unambiguous declared aliases.
        - Nested values must be typed model instances or canonical-keyed mappings
          (raw wire-aliased nested dicts are rejected under by_alias=False, by_name=True).
        """
        resolved = _resolve_canonical_updates(type(self), updates)
        base: dict[str, object] = {name: getattr(self, name) for name in type(self).model_fields}
        revalidated = type(self).model_validate(
            {**base, **resolved},
            by_alias=False,
            by_name=True,
        )
        preserved = set(self.model_fields_set) | set(resolved)
        object.__setattr__(revalidated, "__pydantic_fields_set__", preserved)
        return revalidated


class FrozenModel(FrozenBase):
    """Strict core ADT for JSON-mode boundaries and internal registries."""

    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        strict=True,
        validate_default=True,
        revalidate_instances="always",
        arbitrary_types_allowed=False,
        validate_by_name=True,
        validate_by_alias=True,
        str_strip_whitespace=False,
    )


__all__ = [
    "ExactInt",
    "FiniteFloat",
    "FrozenBase",
    "FrozenModel",
    "_reject_bool",
]
