"""Waza grader compiler: closed grader kinds and fail-closed suite-code trust gating."""

from __future__ import annotations

import shlex
from collections.abc import Mapping
from types import MappingProxyType
from typing import Final, Literal

from expression import Error, Ok, Option
from pydantic import Field

from artagon_eval_core.domain.errors import EvalResult, parse_model
from artagon_eval_core.domain.primitives import NonEmptyStr
from artagon_eval_core.domain.types import FrozenModel, JsonValue, PersistentMap
from artagon_eval_waza._errors import schema_error, untrusted_code_error
from artagon_eval_waza._fp import collect
from artagon_eval_waza._jsonio import (
    JsonObject,
    empty_object,
    opt_list,
    opt_object,
    opt_str,
    require_object,
    str_items,
    text_or,
)
from artagon_eval_waza.compiler.code_guard import (
    validate_code_expression,
    validate_program_command,
)

__all__ = [
    "GRADER_KINDS",
    "SUITE_CODE_GRADER_KINDS",
    "GraderKind",
    "WazaGrader",
    "compile_graders",
]

GraderKind = Literal[
    "file",
    "diff",
    "json_schema",
    "regex",
    "text",
    "keyword",
    "behavior",
    "action_sequence",
    "skill_invocation",
    "code",
    "program",
    "prompt",
]

GRADER_KINDS: Final[Mapping[str, GraderKind]] = MappingProxyType(
    {
        "file": "file",
        "diff": "diff",
        "json_schema": "json_schema",
        "regex": "regex",
        "text": "text",
        "keyword": "keyword",
        "behavior": "behavior",
        "action_sequence": "action_sequence",
        "skill_invocation": "skill_invocation",
        "code": "code",
        "program": "program",
        "prompt": "prompt",
    }
)
SUITE_CODE_GRADER_KINDS: Final[frozenset[GraderKind]] = frozenset({"code", "program"})


class WazaGrader(FrozenModel):
    """One compiled grader; `code`/`program` kinds exist only under explicit suite trust."""

    kind: GraderKind
    name: NonEmptyStr
    config: PersistentMap[str, JsonValue] = Field(default_factory=empty_object)
    code_expressions: tuple[NonEmptyStr, ...] = ()
    program_argv: tuple[NonEmptyStr, ...] = ()

    @property
    def executes_suite_code(self) -> bool:
        return self.kind in SUITE_CODE_GRADER_KINDS


def _single(text: str) -> tuple[str, ...]:
    return (text,)


def _validate_exprs(items: tuple[str, ...]) -> EvalResult[tuple[str, ...]]:
    if len(items) == 0:
        return Error(schema_error("invalid_waza_task"))
    return collect(items, validate_code_expression)


def _code_expressions(config: JsonObject) -> EvalResult[tuple[str, ...]]:
    def merge(listed: tuple[str, ...]) -> EvalResult[tuple[str, ...]]:
        def append(found: Option[str]) -> tuple[str, ...]:
            extra: tuple[str, ...] = found.map(_single).default_value(())
            return listed + extra

        return opt_str(config, "expression").map(append)

    return (
        opt_list(config, "assertions")
        .bind(lambda raw: str_items(raw, "invalid_waza_task"))
        .bind(merge)
        .bind(_validate_exprs)
    )


def _shlex_argv(text: str) -> EvalResult[tuple[str, ...]]:
    try:
        return Ok(tuple(shlex.split(text)))
    except ValueError:
        return Error(schema_error("invalid_waza_task"))


def _program_argv(config: JsonObject) -> EvalResult[tuple[str, ...]]:
    raw = config.get("command")
    if isinstance(raw, str):
        argv = _shlex_argv(raw)
    elif isinstance(raw, tuple):
        argv = str_items(raw, "invalid_waza_task")
    else:
        return Error(schema_error("invalid_waza_task"))
    return argv.bind(validate_program_command)


def _grader_kind(body: JsonObject) -> EvalResult[GraderKind]:
    raw = body.get("type")
    kind = GRADER_KINDS.get(raw.strip().lower()) if isinstance(raw, str) else None
    if kind is None:
        return Error(schema_error("unsupported_waza_grader"))
    return Ok(kind)


def _build(
    kind: GraderKind, name: str, config: JsonObject, *, trust_suite_code: bool
) -> EvalResult[WazaGrader]:
    if kind in SUITE_CODE_GRADER_KINDS and not trust_suite_code:
        return Error(untrusted_code_error())
    if kind == "code":
        return _code_expressions(config).bind(
            lambda exprs: parse_model(
                WazaGrader,
                {"kind": kind, "name": name, "config": config, "code_expressions": exprs},
            )
        )
    if kind == "program":
        return _program_argv(config).bind(
            lambda argv: parse_model(
                WazaGrader,
                {"kind": kind, "name": name, "config": config, "program_argv": argv},
            )
        )
    return parse_model(WazaGrader, {"kind": kind, "name": name, "config": config})


def _compile_one(
    indexed: tuple[int, JsonValue], *, trust_suite_code: bool
) -> EvalResult[WazaGrader]:
    index, raw = indexed

    def with_body(body: JsonObject) -> EvalResult[WazaGrader]:
        name = opt_str(body, "name").map(lambda found: text_or(found, f"grader_{index:02d}"))
        return _grader_kind(body).bind(
            lambda kind: name.bind(
                lambda label: opt_object(body, "config").bind(
                    lambda config: _build(kind, label, config, trust_suite_code=trust_suite_code)
                )
            )
        )

    return require_object(raw, "invalid_waza_grader").bind(with_body)


def compile_graders(
    raws: tuple[JsonValue, ...], *, trust_suite_code: bool
) -> EvalResult[tuple[WazaGrader, ...]]:
    """Compile graders in order; the first unsupported or untrusted grader fails the suite."""
    indexed = tuple(enumerate(raws, start=1))
    return collect(indexed, lambda item: _compile_one(item, trust_suite_code=trust_suite_code))
