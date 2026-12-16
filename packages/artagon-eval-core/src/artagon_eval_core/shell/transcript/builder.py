"""Per-decode accumulator turning raw transcript events into a redacted DecodedTranscript."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial

from expression import NOTHING, Some

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import MODEL_SENTINELS, HarnessName, RedactedStr
from artagon_eval_core.domain.trace_models import ToolCallStatus
from artagon_eval_core.ports.effects import SecretScrubberPort
from artagon_eval_core.shell.transcript.common import (
    RECORD_FAULTS,
    DecodedReasoning,
    DecodedToolCall,
    DecodedTranscript,
    DecodedUsage,
    ReasoningKind,
    TranscriptFormat,
    build_model,
    get_str,
    is_object,
    is_sequence,
    keep_valid,
    sum_usage,
    to_json_value,
)

MAX_RESULT_SUMMARY_CHARS = 2000
MAX_REASONING_TEXT_CHARS = 4000
MAX_REASONING_ITEMS = 256


@dataclass(slots=True)
class _RawCall:
    tool_use_id: str | None
    tool_name: str
    arguments: object = None
    status: ToolCallStatus = "unknown"
    result_text: str | None = None


@dataclass(slots=True)
class _RawReasoning:
    item_id: str | None
    kind: ReasoningKind
    text: str | None = None
    encrypted_present: bool = False


@dataclass(slots=True)
class TranscriptAccumulator:
    """Mutable, call-local builder; never shared across decodes or modules."""

    harness: HarnessName
    source_format: TranscriptFormat
    skipped_lines: int = 0
    event_count: int = 0
    session_id: str | None = None
    model: str | None = None
    final_text: str | None = None
    _calls: list[_RawCall] = field(default_factory=list[_RawCall])
    _by_id: dict[str, _RawCall] = field(default_factory=dict[str, _RawCall])
    _reasoning: list[_RawReasoning] = field(default_factory=list[_RawReasoning])
    _reasoning_by_id: dict[str, _RawReasoning] = field(default_factory=dict[str, _RawReasoning])
    _usage: list[DecodedUsage] = field(default_factory=list[DecodedUsage])

    def observe_session_id(self, session_id: str | None) -> None:
        if session_id is not None and session_id.strip():
            digest = hashlib.sha256(session_id.strip().encode("utf-8")).hexdigest()[:16]
            self.session_id = f"sess-{digest}"

    def observe_model(self, model: str | None) -> None:
        if model is not None and model.strip().lower() not in MODEL_SENTINELS:
            self.model = model.strip()

    def observe_text(self, text: str | None) -> None:
        if text is not None and text.strip():
            self.final_text = text

    def add_usage(self, usage: DecodedUsage) -> None:
        self._usage.append(usage)

    def replace_usage(self, usage: DecodedUsage) -> None:
        self._usage = [usage]

    def upsert_call(
        self,
        tool_use_id: str | None,
        tool_name: str | None,
        arguments: object = None,
        status: ToolCallStatus = "unknown",
    ) -> None:
        """Insert a call, or refresh name/arguments/status of an already-seen call id."""
        existing = self._by_id.get(tool_use_id) if tool_use_id else None
        if existing is None:
            if tool_name is None:
                return
            call = _RawCall(tool_use_id, tool_name, arguments, status)
            self._calls.append(call)
            if tool_use_id:
                self._by_id[tool_use_id] = call
            return
        existing.tool_name = tool_name or existing.tool_name
        existing.arguments = existing.arguments if arguments is None else arguments
        existing.status = existing.status if status == "unknown" else status

    def set_result(self, tool_use_id: str | None, status: ToolCallStatus, text: str | None) -> None:
        call = self._by_id.get(tool_use_id) if tool_use_id else None
        if call is not None:
            call.status = status
            call.result_text = text

    def upsert_reasoning(
        self,
        item_id: str | None,
        kind: ReasoningKind,
        text: str | None = None,
        *,
        encrypted_present: bool = False,
    ) -> None:
        """Insert or update a reasoning/thinking/commentary entry (never stores encrypted blobs)."""
        cleaned = text if text is not None and text.strip() else None
        if cleaned is None and not encrypted_present:
            return
        existing = self._reasoning_by_id.get(item_id) if item_id else None
        if existing is not None:
            _merge_raw_reasoning(existing, kind, cleaned, encrypted_present)
            return
        if len(self._reasoning) >= MAX_REASONING_ITEMS:
            return
        entry = _RawReasoning(item_id, kind, cleaned, encrypted_present)
        self._reasoning.append(entry)
        if item_id:
            self._reasoning_by_id[item_id] = entry

    def absorb[T](self, handle: Callable[[], T], fallback: T) -> T:
        """Count one event and apply its handler; an event that raises is skipped, not fatal."""
        self.event_count += 1
        try:
            return handle()
        except RECORD_FAULTS:
            self.skipped_lines += 1
            return fallback

    def build(self, scrubber: SecretScrubberPort) -> EvalResult[DecodedTranscript]:
        """Redact every free-text and JSON field before constructing frozen records.

        Degrades per record: a tool call that fails validation is dropped and counted in
        `skipped_lines`, and a model name that fails validation is reported as absent.
        """
        built = keep_valid(partial(_build_call, scrubber=scrubber), self._calls, "transcript")
        reasoning = keep_valid(
            partial(_build_reasoning, source_format=self.source_format, scrubber=scrubber),
            self._reasoning,
            "transcript",
        )
        dropped = (len(self._calls) - len(built)) + (len(self._reasoning) - len(reasoning))
        fields: dict[str, object] = {
            "harness": self.harness,
            "source_format": self.source_format,
            "session_id": Some(self.session_id) if self.session_id else NOTHING,
            "observed_model": Some(self.model) if self.model else NOTHING,
            "tool_calls": built,
            "reasoning_items": reasoning,
            "usage": sum_usage(self._usage),
            "final_output_text": (
                Some(scrubber.scrub(self.final_text)) if self.final_text else NOTHING
            ),
            "event_count": self.event_count,
            "skipped_lines": self.skipped_lines + dropped,
        }
        return build_model(DecodedTranscript, fields).or_else_with(
            lambda _: build_model(DecodedTranscript, {**fields, "observed_model": NOTHING})
        )


def _merge_raw_reasoning(
    existing: _RawReasoning, kind: ReasoningKind, cleaned: str | None, encrypted_present: bool
) -> None:
    if cleaned is not None:
        existing.text = cleaned
        existing.kind = kind
    existing.encrypted_present = existing.encrypted_present or encrypted_present


def _scrub_bounded(text: str, max_chars: int, scrubber: SecretScrubberPort) -> RedactedStr:
    """Scrub before clipping so secrets spanning the clip boundary never leak partially."""
    scrubbed = scrubber.scrub(text)
    if len(scrubbed) <= max_chars:
        return scrubbed
    return scrubber.scrub(str(scrubbed)[:max_chars])


def _scrub_reasoning_id(raw_id: str, scrubber: SecretScrubberPort) -> RedactedStr:
    """Scrub `item_id` while preserving uniqueness when redaction rewrites distinct raw IDs."""
    scrubbed = scrubber.scrub(raw_id)
    if str(scrubbed) == raw_id:
        return scrubbed
    tag = hashlib.sha256(raw_id.encode("utf-8")).hexdigest()[:12]
    return scrubber.scrub(f"{scrubbed}#{tag}")


def _build_reasoning(
    raw: _RawReasoning, *, source_format: TranscriptFormat, scrubber: SecretScrubberPort
) -> EvalResult[DecodedReasoning]:
    scrubbed_id = _scrub_reasoning_id(raw.item_id, scrubber) if raw.item_id else None
    scrubbed = (
        _scrub_bounded(raw.text, MAX_REASONING_TEXT_CHARS, scrubber)
        if raw.text is not None
        else None
    )
    return build_model(
        DecodedReasoning,
        {
            "item_id": Some(scrubbed_id) if scrubbed_id else NOTHING,
            "kind": raw.kind,
            "text": Some(scrubbed) if scrubbed is not None else NOTHING,
            "encrypted_present": raw.encrypted_present,
            "source_format": source_format,
        },
    )


def _build_call(raw: _RawCall, scrubber: SecretScrubberPort) -> EvalResult[DecodedToolCall]:
    summary = (
        _scrub_bounded(raw.result_text, MAX_RESULT_SUMMARY_CHARS, scrubber)
        if raw.result_text
        else None
    )
    return build_model(
        DecodedToolCall,
        {
            "tool_use_id": Some(raw.tool_use_id) if raw.tool_use_id else NOTHING,
            "tool_name": raw.tool_name,
            "status": raw.status,
            "arguments": scrubber.scrub_json(to_json_value(raw.arguments)),
            "result_summary": Some(summary) if summary else NOTHING,
        },
    )


def text_of(value: object) -> str | None:
    """Flatten a string or a list of `{type: text, text}` blocks into plain text."""
    if isinstance(value, str):
        return value
    if is_sequence(value):
        parts = [_block_text(item) for item in value]
        joined = "\n".join(part for part in parts if part)
        return joined or None
    return None


def _block_text(item: object) -> str:
    if isinstance(item, str):
        return item
    if is_object(item):
        return get_str(item, "text") or ""
    return ""
