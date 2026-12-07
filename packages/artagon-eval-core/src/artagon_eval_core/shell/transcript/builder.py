"""Per-decode accumulator turning raw transcript events into a redacted DecodedTranscript."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial

from expression import NOTHING, Some

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import MODEL_SENTINELS, HarnessName
from artagon_eval_core.domain.trace_models import ToolCallStatus
from artagon_eval_core.ports.effects import SecretScrubberPort
from artagon_eval_core.shell.transcript.common import (
    RECORD_FAULTS,
    DecodedToolCall,
    DecodedTranscript,
    DecodedUsage,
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


@dataclass(slots=True)
class _RawCall:
    tool_use_id: str | None
    tool_name: str
    arguments: object = None
    status: ToolCallStatus = "unknown"
    result_text: str | None = None


@dataclass(slots=True)
class TranscriptAccumulator:
    """Mutable, call-local builder; never shared across decodes or modules."""

    harness: HarnessName
    source_format: TranscriptFormat
    skipped_lines: int = 0
    event_count: int = 0
    model: str | None = None
    final_text: str | None = None
    _calls: list[_RawCall] = field(default_factory=list[_RawCall])
    _by_id: dict[str, _RawCall] = field(default_factory=dict[str, _RawCall])
    _usage: list[DecodedUsage] = field(default_factory=list[DecodedUsage])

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
        fields: dict[str, object] = {
            "harness": self.harness,
            "source_format": self.source_format,
            "observed_model": Some(self.model) if self.model else NOTHING,
            "tool_calls": built,
            "usage": sum_usage(self._usage),
            "final_output_text": (
                Some(scrubber.scrub(self.final_text)) if self.final_text else NOTHING
            ),
            "event_count": self.event_count,
            "skipped_lines": self.skipped_lines + len(self._calls) - len(built),
        }
        return build_model(DecodedTranscript, fields).or_else_with(
            lambda _: build_model(DecodedTranscript, {**fields, "observed_model": NOTHING})
        )


def _build_call(raw: _RawCall, scrubber: SecretScrubberPort) -> EvalResult[DecodedToolCall]:
    summary = raw.result_text[:MAX_RESULT_SUMMARY_CHARS] if raw.result_text else None
    return build_model(
        DecodedToolCall,
        {
            "tool_use_id": Some(raw.tool_use_id) if raw.tool_use_id else NOTHING,
            "tool_name": raw.tool_name,
            "status": raw.status,
            "arguments": scrubber.scrub_json(to_json_value(raw.arguments)),
            "result_summary": Some(scrubber.scrub(summary)) if summary else NOTHING,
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
