"""Per-CLI transcript decoders, OTLP reduction, and 4-layer trial-trace fusion."""

from __future__ import annotations

from typing import assert_never

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import HarnessName
from artagon_eval_core.ports.effects import SecretScrubberPort
from artagon_eval_core.shell.transcript.agy import decode_agy_brain, decode_agy_stream
from artagon_eval_core.shell.transcript.claude import decode_claude
from artagon_eval_core.shell.transcript.codex import (
    decode_codex_exec,
    decode_codex_rollout,
    merge_codex_transcripts,
)
from artagon_eval_core.shell.transcript.common import (
    DecodedReasoning,
    DecodedToolCall,
    DecodedTranscript,
    DecodedUsage,
    ReasoningKind,
    TranscriptFormat,
)
from artagon_eval_core.shell.transcript.copilot import decode_copilot, decode_copilot_usage_file
from artagon_eval_core.shell.transcript.fusion import fuse_trial_trace
from artagon_eval_core.shell.transcript.fusion_hooks import TrialIdentity, normalize_hook_events
from artagon_eval_core.shell.transcript.otel_reducer import OtelSummary, ReducedSpan, reduce_otel

__all__ = [
    "DecodedReasoning",
    "DecodedToolCall",
    "DecodedTranscript",
    "DecodedUsage",
    "OtelSummary",
    "ReasoningKind",
    "ReducedSpan",
    "TranscriptFormat",
    "TrialIdentity",
    "decode_agy_brain",
    "decode_agy_stream",
    "decode_claude",
    "decode_codex_exec",
    "decode_codex_rollout",
    "decode_copilot",
    "decode_copilot_usage_file",
    "decode_transcript",
    "fuse_trial_trace",
    "merge_codex_transcripts",
    "normalize_hook_events",
    "reduce_otel",
]


def decode_transcript(
    harness: HarnessName, text: str, scrubber: SecretScrubberPort
) -> EvalResult[DecodedTranscript]:
    """Decode a harness's primary stdout stream (claude/codex/agy stream, copilot events)."""
    match harness:
        case "claude":
            return decode_claude(text, scrubber)
        case "codex":
            return decode_codex_exec(text, scrubber)
        case "agy":
            return decode_agy_stream(text, scrubber)
        case "copilot":
            return decode_copilot(text, scrubber)
        case _:
            assert_never(harness)
