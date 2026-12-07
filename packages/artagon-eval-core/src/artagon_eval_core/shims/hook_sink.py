"""Authenticate one scrubbed lifecycle hook over a Unix socket or private journal."""

from __future__ import annotations

import hmac
import json
import os
import signal
import socket
import sys
import time

from artagon_eval_core.shims._hot_io import (
    append,
    clean_text,
    cleaner_for,
    is_object,
    load_descriptor,
    parse,
    scrub_node,
)
from artagon_eval_core.shims.wire import HotPathShimDescriptor, encode_json_bytes

TYPE_CHECKING = False  # ADR-0012: keep `typing` off the cold-import path
if TYPE_CHECKING:
    from collections.abc import Sequence
    from types import FrameType

    from artagon_eval_core.shims.scrub import StdlibSecretScrubber

_MAX_INPUT = 4 * 1024 * 1024


def _args(argv: list[str]) -> tuple[str, str, str]:
    ack = ""
    if argv[-1:] == ["--agy-allow"]:
        _ = argv.pop()
        ack = '{"decision":"allow"}\n'
    parts = argv
    if parts[:1] == ["--descriptor"]:
        parts = parts[1:]
    if parts[:1] == ["--event"]:
        parts.insert(0, os.environ["ARTHARNESS_DESCRIPTOR"])
    if parts[1:2] == ["--event"]:
        del parts[1]
    if len(parts) != 2 or not all(parts):
        raise ValueError
    return parts[0], parts[1], ack


def _input() -> tuple[dict[str, object], bool]:
    raw = sys.stdin.buffer.read(_MAX_INPUT + 1)
    if len(raw) > _MAX_INPUT:
        return {}, True
    try:
        obj = parse(raw or b"{}")
    except (ValueError, UnicodeError, RecursionError):
        return {}, True
    return (obj, False) if is_object(obj) else ({"_value": obj}, False)


def _frame(record: dict[str, object], key: bytes, transport: str) -> bytes:
    body = dict(record, transport=transport)
    canonical = json.dumps(
        body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()
    body["hmac_sha256"] = hmac.digest(key, canonical, "sha256").hex()
    return encode_json_bytes(body, force_stdlib=True)


def _identifier(payload: dict[str, object], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        value = payload.get(key)
        if isinstance(value, str):
            return value
    return None


def _identity(desc: HotPathShimDescriptor, event_name: str) -> dict[str, object]:
    # Descriptor identity is control-plane data. It never goes through the secret scrubber,
    # so an ambient or declared secret cannot rewrite the trial that a frame belongs to.
    return dict(
        schema_version="harness-eval-hook-event/v1",
        trial_id=clean_text(desc.trial_id),
        harness=clean_text(desc.harness),
        event_name=event_name,
        recv_wall_ns=time.time_ns(),
        recv_mono_ns=time.monotonic_ns(),
        pid=os.getpid(),
        ppid=os.getppid(),
    )


def _record(
    base: dict[str, object], raw: dict[str, object], truncated: bool, cleaner: StdlibSecretScrubber
) -> dict[str, object]:
    obj = scrub_node(raw, cleaner)
    if not is_object(obj):
        raise TypeError
    return dict(
        base,
        payload=obj,
        truncated=truncated,
        tool_name=_identifier(obj, ("tool_name", "toolName", "tool")),
        tool_use_id=_identifier(obj, ("tool_use_id", "toolUseId", "tool_call_id", "id")),
        turn_id=_identifier(obj, ("turn_id", "turnId", "session_id", "sessionId")),
    )


def _reason(exc: Exception) -> str:
    if isinstance(exc, RecursionError):
        return "payload_too_deep"
    return "payload_not_encodable" if isinstance(exc, UnicodeError) else "payload_invalid"


def _fallback(base: dict[str, object], exc: Exception) -> dict[str, object]:
    """Keep the event visible when its payload cannot be scrubbed or serialized."""
    return dict(
        base,
        payload={},
        truncated=True,
        reason=_reason(exc),
        tool_name=None,
        tool_use_id=None,
        turn_id=None,
    )


def _deliver(desc: HotPathShimDescriptor, event: str) -> None:
    key = bytes.fromhex(desc.hook_hmac_key_hex)
    if len(key) != 32:
        raise ValueError
    raw, truncated = _input()
    cleaner = cleaner_for(desc, {**os.environ, **desc.injected_env})
    base = _identity(desc, cleaner.scrub_text(clean_text(event)))
    try:
        record = _record(base, raw, truncated, cleaner)
        frame = _frame(record, key, "unix_socket")
    except (ValueError, TypeError, RecursionError, UnicodeError) as exc:
        record = _fallback(base, exc)
        frame = _frame(record, key, "unix_socket")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(0.20)
            client.connect(desc.hook_socket_path)
            client.sendall(frame)
    except OSError:
        append(desc.hook_fallback_path, _frame(record, key, "hmac_append"))


def _timeout(_signum: int, _frame: FrameType | None) -> None:
    raise TimeoutError


def main(argv: Sequence[str] | None = None) -> int:
    ack = ""
    _ = signal.signal(signal.SIGALRM, _timeout)
    _ = signal.alarm(4)
    try:
        path, event, ack = _args(list(sys.argv[1:] if argv is None else argv))
        desc = load_descriptor(path)
        ack = desc.hook_stdout_acks.get(event, ack)
        _deliver(desc, event)
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        _ = sys.stderr.write("Hook telemetry delivery failed\n")
    finally:
        _ = signal.alarm(0)
    _ = sys.stdout.write(ack)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
