"""Waza `tasks/*.yaml` compiler: ids, prompts, input files, split labels, and graders."""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import PurePosixPath
from types import MappingProxyType
from typing import Final

from expression import NOTHING, Error, Ok, Option, Some
from pydantic import Field
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult, parse_model
from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.primitives import (
    NonEmptyStr,
    RelativeRepoPath,
    SafeId,
    Sha256Hex,
    TaskSplit,
)
from artagon_eval_core.domain.splits import has_duplicate_ids, normalize_task_split
from artagon_eval_core.domain.types import FrozenModel, JsonValue
from artagon_eval_waza._errors import schema_error, split_error
from artagon_eval_waza._fp import collect
from artagon_eval_waza._jsonio import (
    JsonObject,
    LoadedDoc,
    opt_list,
    opt_object,
    opt_str,
    text_or,
)
from artagon_eval_waza.compiler.graders import WazaGrader, compile_graders

__all__ = [
    "WazaInputFile",
    "WazaTask",
    "compile_task",
    "normalize_waza_split",
    "resolve_task_split",
    "sanitize_task_id",
]

_ID_BAD_RE: Final[re.Pattern[str]] = re.compile(r"[^A-Za-z0-9_.-]+")
_SPLIT_TAG_PREFIX: Final[str] = "split:"
# Waza suites use `validation`; core SPLIT_ALIASES does not list it, so map it here first.
_WAZA_SPLIT_ALIASES: Final[Mapping[str, str]] = MappingProxyType({"validation": "val"})


class WazaInputFile(FrozenModel):
    path: RelativeRepoPath
    content: NullableOption[str] = NOTHING


class WazaTask(FrozenModel):
    """Compiled Waza task; `split` is NOTHING only for legacy unsplit v1 tasks."""

    task_id: SafeId
    display_name: NonEmptyStr
    prompt: NonEmptyStr
    split: NullableOption[TaskSplit] = NOTHING
    graders: tuple[WazaGrader, ...] = ()
    input_files: tuple[WazaInputFile, ...] = Field(default=())
    source_rel: RelativeRepoPath
    content_sha256: Sha256Hex


def sanitize_task_id(raw: str) -> str:
    """Map an arbitrary Waza task id onto the SafeId alphabet (deterministic, <= 120 chars)."""
    clean = _ID_BAD_RE.sub("-", raw.strip())
    if not clean or not clean[0].isalnum():
        clean = f"id-{clean}"
    return clean[:120]


def _some(split: TaskSplit) -> Option[TaskSplit]:
    return Some(split)


def normalize_waza_split(raw: str) -> EvalResult[Option[TaskSplit]]:
    """Core alias normalization plus the Waza-only `validation` -> `val` alias."""
    clean = raw.strip().lower()
    return normalize_task_split(_WAZA_SPLIT_ALIASES.get(clean, clean)).map(_some)


def _split_value(raw: JsonValue) -> EvalResult[Option[TaskSplit]]:
    if isinstance(raw, str):
        return normalize_waza_split(raw)
    return Error(split_error("invalid_task_split"))


def _split_tag(tag: str) -> str | None:
    clean = tag.strip()
    if clean.lower().startswith(_SPLIT_TAG_PREFIX):
        return clean[len(_SPLIT_TAG_PREFIX) :]
    return None


def _tag_split(tags: tuple[JsonValue, ...]) -> EvalResult[Option[TaskSplit]]:
    labels = tuple(_split_tag(tag) if isinstance(tag, str) else "" for tag in tags)
    found = tuple(label for label in labels if label is not None)
    if "" in labels or len(found) > 1:
        return Error(split_error("invalid_task_split"))
    return normalize_waza_split(found[0]) if found else Ok(NOTHING)


def resolve_task_split(body: JsonObject) -> EvalResult[Option[TaskSplit]]:
    """Merge top-level `split` with a `split:<x>` tag; disagreement fails closed."""
    raw_top = body.get("split")
    top: EvalResult[Option[TaskSplit]] = Ok(NOTHING) if raw_top is None else _split_value(raw_top)
    raw_tags = opt_list(body, "tags").map_error(lambda _err: split_error("invalid_task_split"))

    def merge(first: Option[TaskSplit], second: Option[TaskSplit]) -> EvalResult[Option[TaskSplit]]:
        if first.is_some() and second.is_some() and first != second:
            return Error(split_error("invalid_task_split"))
        return Ok(first.or_else(second))

    return top.bind(
        lambda first: raw_tags.bind(_tag_split).bind(lambda second: merge(first, second))
    )


def _input_entry(raw: JsonValue) -> EvalResult[WazaInputFile]:
    if isinstance(raw, str):
        payload: object = {"path": raw}
    elif isinstance(raw, HashTrieMap):
        payload = {"path": raw.get("path"), "content": raw.get("content")}
    else:
        return Error(schema_error("invalid_waza_input_file"))
    return parse_model(WazaInputFile, payload).map_error(
        lambda _err: schema_error("invalid_waza_input_file")
    )


def _input_files(body: JsonObject, inputs: JsonObject) -> EvalResult[tuple[WazaInputFile, ...]]:
    def check(files: tuple[WazaInputFile, ...]) -> EvalResult[tuple[WazaInputFile, ...]]:
        if has_duplicate_ids(tuple(item.path for item in files)):
            return Error(schema_error("duplicate_waza_input_file"))
        return Ok(files)

    return opt_list(inputs, "files").bind(
        lambda listed: opt_list(body, "context_files").bind(
            lambda extra: collect(listed + extra, _input_entry).bind(check)
        )
    )


def _prompt(body: JsonObject, inputs: JsonObject) -> EvalResult[str]:
    def pick(nested: Option[str]) -> EvalResult[str]:
        def choose(top: Option[str]) -> EvalResult[str]:
            text = text_or(nested.or_else(top), "")
            return Ok(text) if len(text) > 0 else Error(schema_error("invalid_waza_task"))

        return opt_str(body, "prompt").bind(choose)

    return opt_str(inputs, "prompt").bind(pick)


def _identity(body: JsonObject, source_rel: str) -> EvalResult[tuple[str, str]]:
    stem = PurePosixPath(source_rel).stem

    def pair(task_id: str, raw_name: Option[str]) -> tuple[str, str]:
        return task_id, text_or(raw_name, task_id)

    return opt_str(body, "id").bind(
        lambda raw_id: opt_str(body, "name").map(
            lambda raw_name: pair(sanitize_task_id(text_or(raw_id, stem)), raw_name)
        )
    )


def compile_task(
    doc: LoadedDoc, source_rel: RelativeRepoPath, *, trust_suite_code: bool
) -> EvalResult[WazaTask]:
    """Compile one decoded task document into a frozen `WazaTask`."""
    body = doc.body

    def build(
        ident: tuple[str, str], prompt: str, inputs: tuple[WazaInputFile, ...]
    ) -> EvalResult[WazaTask]:
        return resolve_task_split(body).bind(
            lambda split: (
                opt_list(body, "graders")
                .bind(lambda raws: compile_graders(raws, trust_suite_code=trust_suite_code))
                .bind(
                    lambda graders: parse_model(
                        WazaTask,
                        {
                            "task_id": ident[0],
                            "display_name": ident[1],
                            "prompt": prompt,
                            "split": split,
                            "graders": graders,
                            "input_files": inputs,
                            "source_rel": source_rel,
                            "content_sha256": doc.sha256,
                        },
                    ).map_error(lambda _err: schema_error("invalid_waza_task"))
                )
            )
        )

    return opt_object(body, "inputs").bind(
        lambda inputs: _identity(body, source_rel).bind(
            lambda ident: _prompt(body, inputs).bind(
                lambda prompt: _input_files(body, inputs).bind(
                    lambda files: build(ident, prompt, files)
                )
            )
        )
    )
