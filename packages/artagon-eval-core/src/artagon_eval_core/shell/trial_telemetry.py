"""Transcript loading and unambiguous session-aware Codex rollout selection."""

from __future__ import annotations

import hashlib
import json
import os
from functools import partial
from pathlib import Path

from expression import Option

from artagon_eval_core.domain.primitives import HarnessName
from artagon_eval_core.ports.effects import SecretScrubberPort
from artagon_eval_core.shell.transcript import (
    DecodedTranscript,
    decode_codex_rollout,
    decode_copilot,
    decode_transcript,
    merge_codex_transcripts,
)
from artagon_eval_core.shell.transcript.common import FaultLog, attempt, is_object, load_json
from artagon_eval_core.shell.trial_io import (
    MAX_TRIAL_TELEMETRY_BYTES,
    TelemetryByteBudget,
    open_sessions_fd,
    read_bounded_text,
    read_confined_file_bounded,
    read_confined_jsonl,
    read_fd_bounded,
    read_jsonl_objects,
    rel_parts,
    walk_rollouts_fd,
)
from artagon_eval_core.shell.workspace import TrialLayout

__all__ = [
    "TelemetryByteBudget",
    "find_codex_rollout_paths",
    "read_bounded_text",
    "read_confined_file_bounded",
    "read_confined_jsonl",
    "read_jsonl_objects",
    "read_otel_records",
    "read_transcripts",
]


def find_codex_rollout_paths(
    trial_root: Path, harness_home: Path, *, root_fd: int | None = None
) -> tuple[Path, ...]:
    """Discover bounded non-symlink `rollout-*.jsonl` files anchored strictly inside `trial_root`."""
    opened = open_sessions_fd(trial_root, harness_home, root_fd=root_fd)
    if opened is None:
        return ()
    sessions_fd, prefix = opened
    real_root = Path(os.path.realpath(trial_root))
    found: list[Path] = []

    def record(parts: tuple[str, ...], fd: int) -> None:
        os.close(fd)
        found.append(real_root.joinpath(*parts))

    try:
        walk_rollouts_fd(sessions_fd, prefix, record)
    finally:
        os.close(sessions_fd)
    return tuple(found)


def _read_codex_rollouts(
    layout: TrialLayout,
    scrubber: SecretScrubberPort,
    log: FaultLog,
    budget: TelemetryByteBudget,
    *,
    root_fd: int | None = None,
) -> tuple[DecodedTranscript, ...]:
    opened = open_sessions_fd(layout.root, layout.harness_home, root_fd=root_fd)
    if opened is None:
        return ()
    sessions_fd, prefix = opened
    decoded: list[DecodedTranscript] = []

    def consume(_parts: tuple[str, ...], fd: int) -> None:
        text = read_fd_bounded(fd, MAX_TRIAL_TELEMETRY_BYTES, budget, log)
        if text is None:
            return
        item = attempt(partial(decode_codex_rollout, text, scrubber), "codex_rollout", log)
        if item.is_some():
            for _ in range(item.value.skipped_lines):
                log.note("codex_rollout", "skipped_line")
            decoded.append(item.value)

    try:
        walk_rollouts_fd(sessions_fd, prefix, consume, log=log)
    finally:
        os.close(sessions_fd)
    return tuple(decoded)


def _snapshot_key(rollout: DecodedTranscript) -> tuple[int, int, int, int, int, str]:
    digest = hashlib.sha256(rollout.model_dump_json().encode("utf-8")).hexdigest()
    return (
        rollout.event_count,
        rollout.usage.input_tokens.default_value(-1),
        rollout.usage.output_tokens.default_value(-1),
        len(rollout.reasoning_items),
        len(rollout.tool_calls),
        digest,
    )


def _rollout_match_score(stream: DecodedTranscript, rollout: DecodedTranscript) -> int:
    signals = (
        (stream.usage.input_tokens, rollout.usage.input_tokens, 4),
        (stream.usage.output_tokens, rollout.usage.output_tokens, 4),
        (stream.final_output_text, rollout.final_output_text, 2),
        (stream.observed_model, rollout.observed_model, 1),
    )
    return sum(w for left, right, w in signals if left.is_some() and left == right)


def _select_same_session(
    stream: DecodedTranscript, rollouts: tuple[DecodedTranscript, ...], log: FaultLog
) -> DecodedTranscript | None:
    sid = stream.session_id
    if any(r.session_id.is_some() and r.session_id != sid for r in rollouts):
        log.note("codex_rollout", "foreign_session_ignored")
    matching = [r for r in rollouts if r.session_id == sid]
    if not matching:
        log.note("codex_rollout", "session_mismatch")
        return None
    return max(matching, key=_snapshot_key)


def _select_idless(
    stream: DecodedTranscript, rollouts: tuple[DecodedTranscript, ...], log: FaultLog
) -> DecodedTranscript | None:
    if len(rollouts) == 1:
        return rollouts[0]
    ranked = sorted(
        ((_rollout_match_score(stream, r), r) for r in rollouts), key=lambda x: x[0], reverse=True
    )
    if ranked[0][0] > 0 and ranked[0][0] > ranked[1][0]:
        return ranked[0][1]
    log.note("codex_rollout", "ambiguous_rollout")
    return None


def _select_rollout_without_stream(
    rollouts: tuple[DecodedTranscript, ...], log: FaultLog
) -> tuple[DecodedTranscript, ...]:
    if len(rollouts) == 1:
        return rollouts
    ranked = sorted(((_snapshot_key(r)[:3], r) for r in rollouts), key=lambda x: x[0], reverse=True)
    if ranked[0][0] > ranked[1][0]:
        return (ranked[0][1],)
    log.note("codex_rollout", "ambiguous_rollout")
    return ()


def _decode_codex_layers(
    layout: TrialLayout,
    stdout: str,
    scrubber: SecretScrubberPort,
    log: FaultLog,
    budget: TelemetryByteBudget,
    *,
    root_fd: int | None = None,
) -> tuple[DecodedTranscript, ...]:
    stream: Option[DecodedTranscript] = attempt(
        partial(decode_transcript, "codex", stdout, scrubber), "transcript_layer", log
    )
    rollouts = _read_codex_rollouts(layout, scrubber, log, budget, root_fd=root_fd)
    if not rollouts:
        return tuple(stream.to_list())
    if stream.is_none():
        return _select_rollout_without_stream(rollouts, log)
    primary = (
        _select_same_session(stream.value, rollouts, log)
        if stream.value.session_id.is_some()
        else _select_idless(stream.value, rollouts, log)
    )
    if primary is None:
        return (stream.value,)
    merged = attempt(partial(merge_codex_transcripts, stream.value, primary), "codex_merge", log)
    return (merged.value,) if merged.is_some() else (stream.value,)


def _read_copilot_usage(
    layout: TrialLayout,
    scrubber: SecretScrubberPort,
    log: FaultLog,
    budget: TelemetryByteBudget,
    *,
    root_fd: int | None = None,
) -> tuple[DecodedTranscript, ...]:
    rel = rel_parts(layout.root, layout.trace)
    if rel is None:
        return ()
    text, absent = read_confined_file_bounded(
        layout.root, (*rel, "usage.json"), root_fd=root_fd, budget=budget, log=log
    )
    if absent or text is None:
        return ()
    if not text.strip():
        log.note("copilot_usage", "malformed_json")
        return ()
    parsed = load_json(text).default_value(None)
    if not is_object(parsed):
        log.note("copilot_usage", "malformed_json")
        return ()
    wrapped = json.dumps({"type": "result", "usage": parsed})
    return tuple(
        attempt(partial(decode_copilot, wrapped, scrubber), "copilot_usage", log).to_list()
    )


def read_otel_records(
    layout: TrialLayout,
    harness: HarnessName,
    log: FaultLog,
    budget: TelemetryByteBudget,
    *,
    root_fd: int | None = None,
) -> tuple[object, ...]:
    """Read confined OTLP spans, metrics, and per-harness OTel JSONL under `layout.root`."""
    root = layout.root
    return (
        *read_confined_jsonl(
            root, ("trace", "otel-spans.jsonl"), root_fd=root_fd, budget=budget, log=log
        ),
        *read_confined_jsonl(
            root,
            ("trace", "otel-metrics.jsonl"),
            root_fd=root_fd,
            budget=budget,
            log=log,
            fault_layer="otel_metric",
        ),
        *read_confined_jsonl(
            root,
            ("trace", f"{harness}-otel.jsonl"),
            root_fd=root_fd,
            budget=budget,
            log=log,
            fault_layer="otel_file",
        ),
    )


def read_transcripts(
    layout: TrialLayout,
    harness: HarnessName,
    stdout: str,
    scrubber: SecretScrubberPort,
    log: FaultLog,
    budget: TelemetryByteBudget,
    *,
    root_fd: int | None = None,
) -> tuple[DecodedTranscript, ...]:
    """Decode harness stdout plus isolated Codex rollout files or Copilot usage files."""
    if harness == "codex":
        return _decode_codex_layers(layout, stdout, scrubber, log, budget, root_fd=root_fd)
    primary = attempt(
        partial(decode_transcript, harness, stdout, scrubber), "transcript_layer", log
    )
    extra = (
        _read_copilot_usage(layout, scrubber, log, budget, root_fd=root_fd)
        if harness == "copilot"
        else ()
    )
    return (*primary.to_list(), *extra)
