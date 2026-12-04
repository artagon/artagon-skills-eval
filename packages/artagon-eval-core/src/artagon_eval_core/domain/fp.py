"""Algebraic FP primitives backed by Expression 6.0.1 and Draft 2020-12 wire bridge."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Literal, TypeGuard, final, get_args, get_origin

from expression import NOTHING, Error, Nothing, Ok, Option, Result, Some, TaggedUnion, case, tag
from expression.collections import Block, Map
from pydantic import GetCoreSchemaHandler, GetJsonSchemaHandler
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema, core_schema

__all__ = [
    "NOTHING",
    "Block",
    "Either",
    "Error",
    "Left",
    "Map",
    "Nothing",
    "NullableOption",
    "Ok",
    "Option",
    "Result",
    "Right",
    "Some",
    "TaggedUnion",
    "case",
    "tag",
]


@final
@case
class Left[L]:
    """Left branch of a symmetric non-error binary sum."""

    tag: Literal["left"] = tag()
    value: L


@final
@case
class Right[R]:
    """Right branch of a symmetric non-error binary sum."""

    tag: Literal["right"] = tag()
    value: R


type Either[L, R] = TaggedUnion[Left[L] | Right[R]]


def _type_args(tp: object) -> tuple[object, ...]:
    raw: tuple[object, ...] = get_args(tp)
    return raw


def _type_origin(tp: object) -> object:
    origin: object = get_origin(tp)
    return origin


def _is_some(val: object) -> TypeGuard[Some[object]]:
    return isinstance(val, Some)


def _extract_option_inner_type(source_type: object) -> object:
    """Extract T from Expression's Option[T] (Annotated[Some[T] | Nothing, UnionSchema()])."""
    candidate = source_type
    if _type_origin(candidate) is Annotated:
        candidate = _type_args(candidate)[0]
    for arm in _type_args(candidate):
        if _type_origin(arm) is Some:
            arm_args = _type_args(arm)
            if arm_args:
                return arm_args[0]
    msg = f"NullableOption expected Option[T], got {source_type!r}"
    raise TypeError(msg)


def _unwrap_python_option(val: object) -> object:
    if _is_some(val):
        return val.value
    if isinstance(val, Nothing):
        return None
    return val


def _from_wire_option(val: object) -> Option[object]:
    if val is None or isinstance(val, Nothing):
        return NOTHING
    if _is_some(val):
        return val
    return Some(val)


def _serialize_option(
    opt: Option[object],
    handler: Callable[[object], object],
) -> object:
    match opt:
        case Some(inner):
            return handler(inner)
        case _:
            return None


def _is_json_or_python(schema: CoreSchema) -> TypeGuard[core_schema.JsonOrPythonSchema]:
    return bool(schema["type"] == "json-or-python")


def _is_union_schema(schema: CoreSchema) -> TypeGuard[core_schema.UnionSchema]:
    return bool(schema["type"] == "union")


class _NullableOptionAnnotation:
    """Draft 2020-12 JSON wire bridge keeping Option[T] in Python and T | null on the wire."""

    @classmethod
    def __get_pydantic_core_schema__(
        cls,
        source_type: object,
        handler: GetCoreSchemaHandler,
    ) -> CoreSchema:
        inner_type = _extract_option_inner_type(source_type)
        inner_schema = handler.generate_schema(inner_type)
        wire_union = core_schema.union_schema([inner_schema, core_schema.none_schema()])

        json_direct = core_schema.no_info_after_validator_function(_from_wire_option, wire_union)
        python_schema = core_schema.no_info_after_validator_function(
            _from_wire_option,
            core_schema.no_info_before_validator_function(_unwrap_python_option, wire_union),
        )
        json_schema = core_schema.union_schema([json_direct, python_schema])
        return core_schema.json_or_python_schema(
            json_schema=json_schema,
            python_schema=python_schema,
            serialization=core_schema.wrap_serializer_function_ser_schema(
                _serialize_option,
                schema=wire_union,
                when_used="unless-none",
            ),
        )

    @classmethod
    def __get_pydantic_json_schema__(
        cls,
        schema: CoreSchema,
        handler: GetJsonSchemaHandler,
    ) -> JsonSchemaValue:
        if _is_json_or_python(schema):
            inner = schema["json_schema"]
            if _is_union_schema(inner) and inner["choices"]:
                first = inner["choices"][0]
                if not isinstance(first, tuple):
                    return handler(first)
        return handler(schema)


type NullableOption[T] = Annotated[Option[T], _NullableOptionAnnotation]
