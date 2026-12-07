"""Hardened `reflect_no_tools` policy for gateway requests and backend output (pure, zero I/O).

A reflection request may carry only plain text messages. Any tool definition, tool
choice, tool call, or tool-role message fails closed with `IsolationTamperError` (exit 5).
"""

from __future__ import annotations

import re
from typing import Final, Literal

from expression import NOTHING, Error, Ok, Option, Some
from pydantic import Field
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.primitives import MODEL_SENTINELS, ModelId, static_redacted_literal
from artagon_eval_core.domain.types import FrozenModel, JsonValue
from artagon_eval_core.shell.cassette_io import parse_json_text
from artagon_eval_skillopt._common import tamper, traverse, usage

MAX_REQUEST_BYTES: Final = 1_048_576
MAX_FRAME_DEPTH: Final = 32
FORBIDDEN_TOOL_KEYS: Final[frozenset[str]] = frozenset(
    (
        "tools",
        "tool_choice",
        "functions",
        "function_call",
        "parallel_tool_calls",
        "tool_resources",
        "mcp_servers",
    )
)
FORBIDDEN_MESSAGE_KEYS: Final[frozenset[str]] = frozenset(
    ("tool_calls", "tool_call_id", "function_call", "tool_use", "tool_result")
)
RESPONSE_TOOL_TYPES: Final[frozenset[str]] = frozenset(
    (
        "tool_use",
        "server_tool_use",
        "mcp_tool_use",
        "tool_call",
        "tool_calls",
        "function_call",
        "custom_tool_call",
        "mcp_call",
        "mcp_tool_call",
        "function_call_output",
        "custom_tool_call_output",
        "command_execution",
        "web_search_call",
        "tool_result",
        "tool.execution_start",
        "tool.execution_complete",
    )
)
RESPONSE_TOOL_KEYS: Final[tuple[str, ...]] = (
    "tool_calls",
    "tool_call",
    "function_call",
    "mcp_call",
    "server_tool_use",
    "mcp_tool_use",
    "custom_tool_call",
)
_INERT_SCALARS: Final[frozenset[str]] = frozenset(("", "none"))
_MODEL_RE: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@\[\]-]{0,127}")

type Role = Literal["system", "user", "assistant"]
type JsonObject = HashTrieMap[str, JsonValue]


class ReflectMessage(FrozenModel):
    role: Role
    content: str


class ReflectRequest(FrozenModel):
    """Validated tool-free reflection request. A model sentinel is already `NOTHING`."""

    model: NullableOption[ModelId] = NOTHING
    messages: tuple[ReflectMessage, ...] = Field(min_length=1)


def _tools_refused[T](reason_code: str) -> EvalResult[T]:
    return Error(
        tamper(
            reason_code,
            static_redacted_literal("Reflection request or output carries tool use"),
        )
    )


def _invalid[T](reason_code: str) -> EvalResult[T]:
    return Error(
        usage(reason_code, static_redacted_literal("Gateway reflection request is invalid"))
    )


def is_inert(value: JsonValue) -> bool:
    """Return True for an absent, empty, or explicit `none` tool setting."""
    if value is None or value is False:
        return True
    if isinstance(value, str):
        return value.strip().lower() in _INERT_SCALARS
    return isinstance(value, (tuple, HashTrieMap)) and len(value) == 0


def enforce_no_tools(doc: JsonObject) -> EvalResult[JsonObject]:
    """Reject any live tool schema or tool choice, then strip the inert tool keys."""
    if any(not is_inert(doc[key]) for key in FORBIDDEN_TOOL_KEYS if key in doc):
        return _tools_refused("reflection_tools_not_disabled")
    return Ok(HashTrieMap({k: v for k, v in doc.items() if k not in FORBIDDEN_TOOL_KEYS}))


def normalize_model(raw: JsonValue) -> EvalResult[Option[ModelId]]:
    """Map `MODEL_SENTINELS` (and an absent model) to `NOTHING`; validate a concrete id."""
    if raw is None:
        return Ok(NOTHING)
    if not isinstance(raw, str):
        return _invalid("invalid_reflect_model")
    cleaned = raw.strip()
    if cleaned.lower() in MODEL_SENTINELS:
        return Ok(NOTHING)
    if _MODEL_RE.fullmatch(cleaned) is None:
        return _invalid("invalid_reflect_model")
    return Ok(Some(cleaned))


def _role(raw: JsonValue) -> EvalResult[Role]:
    match raw:
        case "system":
            return Ok("system")
        case "user":
            return Ok("user")
        case "assistant":
            return Ok("assistant")
        case _:
            return _tools_refused("reflection_role_refused")


def _text_part(part: JsonValue) -> EvalResult[str]:
    if isinstance(part, HashTrieMap) and part.get("type") == "text" and len(part) == 2:
        text = part.get("text")
        if isinstance(text, str):
            return Ok(text)
    return _tools_refused("reflection_content_part_refused")


def _content(raw: JsonValue) -> EvalResult[str]:
    if isinstance(raw, str):
        return Ok(raw)
    if isinstance(raw, tuple):
        return traverse(raw, _text_part).map("".join)
    return _invalid("invalid_reflect_message")


def _message(raw: JsonValue) -> EvalResult[ReflectMessage]:
    if not isinstance(raw, HashTrieMap):
        return _invalid("invalid_reflect_message")
    if any(not is_inert(raw[key]) for key in FORBIDDEN_MESSAGE_KEYS if key in raw):
        return _tools_refused("reflection_tools_not_disabled")
    return _role(raw.get("role")).bind(
        lambda role: _content(raw.get("content")).map(
            lambda content: ReflectMessage(role=role, content=content)
        )
    )


def _build(doc: JsonObject) -> EvalResult[ReflectRequest]:
    if any(key not in ("model", "messages") for key in doc):
        return _invalid("invalid_gateway_request")
    messages = doc.get("messages")
    if not isinstance(messages, tuple) or not messages:
        return _invalid("invalid_reflect_messages")
    return normalize_model(doc.get("model")).bind(
        lambda model: traverse(messages, _message).map(
            lambda parsed: ReflectRequest(model=model, messages=parsed)
        )
    )


def _require_object(value: JsonValue) -> EvalResult[JsonObject]:
    return Ok(value) if isinstance(value, HashTrieMap) else _invalid("invalid_gateway_request")


def parse_reflect_request(body: bytes) -> EvalResult[ReflectRequest]:
    """Decode an untrusted request body and apply the tool-free policy."""
    if len(body) > MAX_REQUEST_BYTES:
        return _invalid("gateway_request_too_large")
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        return _invalid("invalid_gateway_request")
    malformed: EvalResult[JsonValue] = _invalid("invalid_gateway_request")
    return (
        parse_json_text(text)
        .or_else(malformed)
        .bind(_require_object)
        .bind(enforce_no_tools)
        .bind(_build)
    )


def _tool_object(node: JsonObject) -> bool:
    frame_type = node.get("type")
    if isinstance(frame_type, str) and frame_type in RESPONSE_TOOL_TYPES:
        return True
    return any(not is_inert(node[key]) for key in RESPONSE_TOOL_KEYS if key in node)


def has_tool_frame(node: JsonValue, depth: int = 0) -> bool:
    """Return True when a decoded output frame records any tool call (fail closed on depth)."""
    if depth > MAX_FRAME_DEPTH:
        return True
    if isinstance(node, tuple):
        return any(has_tool_frame(item, depth + 1) for item in node)
    if isinstance(node, HashTrieMap):
        return _tool_object(node) or any(has_tool_frame(item, depth + 1) for item in node.values())
    return False


def _line_has_tool_frame(line: str) -> bool:
    stripped = line.strip()
    if not stripped.startswith(("{", "[")):
        return False
    parsed = parse_json_text(stripped)
    return isinstance(parsed, Ok) and has_tool_frame(parsed.ok)


def enforce_tool_free_output(stdout: str) -> EvalResult[str]:
    """Reject backend output whose structured frames show that a tool ran."""
    if _line_has_tool_frame(stdout) or any(map(_line_has_tool_frame, stdout.splitlines())):
        return _tools_refused("reflection_tools_not_disabled")
    return Ok(stdout)
