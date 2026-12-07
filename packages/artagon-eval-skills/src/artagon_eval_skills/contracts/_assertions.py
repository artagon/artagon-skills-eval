"""Stage-1b trace/output assertion spec for execution-evals.json (protocol trace_assertion)."""

from __future__ import annotations

from typing import Literal

from expression import NOTHING
from pydantic import Field

from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.primitives import NonEmptyStr, NonNegFloat, NonNegInt
from artagon_eval_core.domain.types import FrozenModel, JsonValue, PersistentMap

__all__ = ["AssertionType", "ExecutionAssertionSpec"]

type AssertionType = Literal[
    "skill_invocation",
    "action_sequence",
    "behavior",
    "output_regex",
    "output_keyword",
    "output_json_schema",
]
type SequenceMode = Literal["exact", "any", "ordered", "unordered", "subsequence", "subset", "all"]
type JsonObject = PersistentMap[str, JsonValue]
type Texts = tuple[NonEmptyStr, ...]


class ExecutionAssertionSpec(FrozenModel):
    """One closed Stage-1b assertion; unknown keys fail closed (`extra="forbid"`)."""

    type: AssertionType
    name: NullableOption[NonEmptyStr] = NOTHING
    required_skills: Texts = ()
    expected_actions: Texts = ()
    actions: Texts = ()
    tools: Texts = ()
    forbidden_tools: Texts = ()
    required_tools: Texts = ()
    ordered: NullableOption[bool] = NOTHING
    mode: NullableOption[SequenceMode] = NOTHING
    allow_extra: NullableOption[bool] = NOTHING
    max_tool_calls: NullableOption[NonNegInt] = NOTHING
    max_duration_ms: NullableOption[NonNegFloat] = NOTHING
    max_tokens: NullableOption[NonNegInt] = NOTHING
    pattern: NullableOption[NonEmptyStr] = NOTHING
    regex_match: Texts = ()
    regex_not_match: Texts = ()
    flags: NullableOption[str] = NOTHING
    case_insensitive: NullableOption[bool] = NOTHING
    case_sensitive: NullableOption[bool] = NOTHING
    keywords: Texts = ()
    contains: Texts = ()
    must_contain: Texts = ()
    not_keywords: Texts = ()
    not_contains: Texts = ()
    must_not_contain: Texts = ()
    match_mode: NullableOption[Literal["all", "any"]] = NOTHING
    schema_doc: NullableOption[JsonObject] = Field(default=NOTHING, alias="schema")
    json_schema: NullableOption[JsonObject] = NOTHING
    config: NullableOption[JsonObject] = NOTHING
