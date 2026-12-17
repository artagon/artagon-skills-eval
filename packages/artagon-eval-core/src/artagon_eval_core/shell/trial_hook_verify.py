"""HMAC verification and authoritative transport stamping for confined hook JSONL files."""

from __future__ import annotations

import hmac
import json
import re
from pathlib import Path
from typing import Final

from artagon_eval_core.domain.trace_models import HookTransport
from artagon_eval_core.shell.transcript.common import FaultLog, is_object
from artagon_eval_core.shell.trial_io import TelemetryByteBudget, read_confined_jsonl

__all__ = ["read_verified_hooks", "verify_hook_frames"]

_HEX64_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}\Z", re.ASCII)


def _is_hex64(value: object) -> bool:
    return isinstance(value, str) and bool(_HEX64_RE.fullmatch(value))


def _valid_frame(frame: object, key: bytes) -> bool:
    if not is_object(frame):
        return False
    tag = frame.get("hmac_sha256")
    if not (isinstance(tag, str) and _is_hex64(tag)):
        return False
    unsigned: dict[str, object] = {k: v for k, v in frame.items() if k != "hmac_sha256"}
    try:
        canonical = json.dumps(
            unsigned, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError):
        return False
    expected = hmac.digest(key, canonical, "sha256").hex()
    return hmac.compare_digest(expected, tag)


def _stamp_transport(frame: object, transport: HookTransport) -> object:
    return {**frame, "transport": transport} if is_object(frame) else frame


def verify_hook_frames(
    frames: tuple[object, ...],
    hmac_key_hex: str | None,
    log: FaultLog,
    *,
    source_transport: HookTransport,
    fault_layer: str,
) -> tuple[object, ...]:
    """Verify hook frames with per-trial HMAC when staged and stamp authoritative transport."""
    if hmac_key_hex is None:
        return tuple(_stamp_transport(frame, source_transport) for frame in frames)
    if not _is_hex64(hmac_key_hex):
        log.note(fault_layer, "hmac_key_invalid")
        return ()
    key = bytes.fromhex(hmac_key_hex)
    verified: list[object] = []
    for frame in frames:
        if _valid_frame(frame, key):
            verified.append(_stamp_transport(frame, source_transport))
        else:
            log.note(fault_layer, "hmac_invalid")
    return tuple(verified)


def _read_hook_channel(
    root: Path,
    filename: str,
    transport: HookTransport,
    fault_layer: str,
    *,
    read_fault_layer: str | None = None,
    hmac_key_hex: str | None,
    log: FaultLog,
    budget: TelemetryByteBudget,
    root_fd: int | None,
) -> tuple[object, ...]:
    raw = read_confined_jsonl(
        root,
        ("trace", filename),
        root_fd=root_fd,
        budget=budget,
        log=log,
        fault_layer=read_fault_layer,
    )
    return verify_hook_frames(
        raw, hmac_key_hex, log, source_transport=transport, fault_layer=fault_layer
    )


def read_verified_hooks(
    root: Path,
    hmac_key_hex: str | None,
    log: FaultLog,
    budget: TelemetryByteBudget,
    *,
    root_fd: int | None = None,
) -> tuple[object, ...]:
    """Read and authenticate both hook files, stamping authoritative source-file transport."""
    sock = _read_hook_channel(
        root,
        "hook-events.jsonl",
        "unix_socket",
        "hook_events",
        hmac_key_hex=hmac_key_hex,
        log=log,
        budget=budget,
        root_fd=root_fd,
    )
    fb = _read_hook_channel(
        root,
        "hook-fallback.jsonl",
        "hmac_append",
        "hook_fallback",
        read_fault_layer="hook_fallback",
        hmac_key_hex=hmac_key_hex,
        log=log,
        budget=budget,
        root_fd=root_fd,
    )
    return (*sock, *fb)
