"""Fail-closed shim receipt validation and HMAC verification for hook frames."""

from __future__ import annotations

import hmac
import os
import re
from collections.abc import Mapping
from typing import Final

from expression import NOTHING, Error, Option, Some

from artagon_eval_core.domain.planner_models import TrialPlan
from artagon_eval_core.domain.trace_models import TraceAuthMode
from artagon_eval_core.ports.effects import SubprocessResult
from artagon_eval_core.shell.custody_dirfd import open_dir_confined
from artagon_eval_core.shell.transcript.common import (
    FaultLog,
    JsonObject,
    is_object,
    is_sequence,
    load_json,
)
from artagon_eval_core.shell.trial_hook_verify import read_verified_hooks, verify_hook_frames
from artagon_eval_core.shell.trial_io import read_confined_file_bounded, rel_parts
from artagon_eval_core.shell.workspace import TrialLayout

__all__ = ["inspect_shim_status", "read_verified_hooks", "verify_hook_frames"]

_SHIM_ERROR_CODES: Final[frozenset[int]] = frozenset((2, 4, 5))
_MAX_RECEIPT_BYTES: Final[int] = 1_048_576
_HEX64_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}\Z", re.ASCII)
_CHILD_TELEMETRY_FILES: Final[tuple[str, ...]] = (
    "child-execs.jsonl",
    "hook-events.jsonl",
    "hook-fallback.jsonl",
    "otel-spans.jsonl",
    "otel-metrics.jsonl",
    "usage.json",
)
_REQUIRED_RECEIPT_KEYS: Final[frozenset[str]] = frozenset(
    (
        "schema_version",
        "trial_id",
        "harness",
        "auth_mode",
        "pin_mode",
        "pid",
        "ppid",
        "started_wall_ns",
        "started_mono_ns",
        "real_binary",
        "observed_binary_sha256",
        "final_argv",
        "cwd",
        "billing_guard_verified",
        "secret_file_consumed",
    )
)
_ALLOWED_RECEIPT_KEYS: Final[frozenset[str]] = _REQUIRED_RECEIPT_KEYS | frozenset(
    ("observed_binary_size", "env_present_keys")
)


def _is_hex64(value: object) -> bool:
    return isinstance(value, str) and bool(_HEX64_RE.fullmatch(value))


def _is_int_min(value: object, minimum: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= minimum


def _is_str_list(value: object) -> bool:
    return (
        is_sequence(value)
        and not isinstance(value, tuple)
        and all(isinstance(x, str) for x in value)
    )


def _read_receipt_json(
    layout: TrialLayout, *, root_fd: int | None = None
) -> tuple[JsonObject | None, bool]:
    rel = rel_parts(layout.root, layout.trace)
    if rel is None:
        return None, False
    text, absent = read_confined_file_bounded(
        layout.root, (*rel, "shim-exec.json"), root_fd=root_fd, max_bytes=_MAX_RECEIPT_BYTES
    )
    if text is None:
        return None, absent
    parsed = load_json(text).default_value(None)
    return (parsed if is_object(parsed) else None), False


def _receipt_identity_ok(
    doc: Mapping[str, object], trial_id: str, plan: TrialPlan, auth_mode: TraceAuthMode
) -> bool:
    return (
        doc.get("schema_version") == "harness-eval-shim-exec/v1"
        and doc.get("trial_id") == trial_id
        and doc.get("harness") == plan.harness
        and doc.get("auth_mode") == auth_mode
        and doc.get("pin_mode") == plan.binary.effective_pin_mode
        and doc.get("billing_guard_verified") is True
        and doc.get("secret_file_consumed") is (auth_mode == "api_key")
    )


def _receipt_ints_ok(doc: Mapping[str, object]) -> bool:
    checks = (("pid", 1), ("ppid", 0), ("started_wall_ns", 0), ("started_mono_ns", 0))
    return all(_is_int_min(doc.get(k), low) for k, low in checks)


def _receipt_optionals_ok(doc: Mapping[str, object], plan: TrialPlan) -> bool:
    if "observed_binary_size" in doc:
        size_val = doc["observed_binary_size"]
        if not (_is_int_min(size_val, 0) and size_val == plan.binary.size):
            return False
    return "env_present_keys" not in doc or _is_str_list(doc["env_present_keys"])


def _receipt_fields_ok(doc: Mapping[str, object], plan: TrialPlan) -> bool:
    real_bin, cwd = doc.get("real_binary"), doc.get("cwd")
    bin_ok = isinstance(real_bin, str) and (
        real_bin == plan.binary.real_binary or "[REDACTED" in real_bin
    )
    cwd_ok = isinstance(cwd, str) and bool(cwd)
    return (
        bin_ok
        and cwd_ok
        and _receipt_optionals_ok(doc, plan)
        and _is_str_list(doc.get("final_argv"))
        and _receipt_ints_ok(doc)
    )


def _receipt_valid(
    doc: Mapping[str, object], trial_id: str, plan: TrialPlan | None, auth_mode: TraceAuthMode
) -> bool:
    if plan is None:
        return False
    keys = frozenset(doc.keys())
    if not (_REQUIRED_RECEIPT_KEYS <= keys <= _ALLOWED_RECEIPT_KEYS):
        return False
    if not (_receipt_identity_ok(doc, trial_id, plan, auth_mode) and _receipt_fields_ok(doc, plan)):
        return False
    observed_sha = doc.get("observed_binary_sha256")
    if not (
        isinstance(observed_sha, str) and _is_hex64(observed_sha) and _is_hex64(plan.binary.sha256)
    ):
        return False
    return hmac.compare_digest(observed_sha, plan.binary.sha256)


def _has_sessions_entries(layout: TrialLayout, *, root_fd: int | None = None) -> bool:
    rel = rel_parts(layout.root, layout.harness_home)
    if rel is None:
        return True
    opened = open_dir_confined(layout.root, (*rel, "sessions"), root_fd=root_fd)
    if isinstance(opened, Error):
        return True
    if opened.ok is None:
        return False
    try:
        with os.scandir(opened.ok) as entries:
            return next(entries, None) is not None
    except OSError:
        return True
    finally:
        os.close(opened.ok)


def _dir_contains_any(dir_fd: int, names: tuple[str, ...]) -> bool:
    for name in names:
        try:
            _ = os.lstat(name, dir_fd=dir_fd)
        except FileNotFoundError:
            continue
        except OSError:
            return True
        return True
    return False


def _has_child_telemetry(layout: TrialLayout, *, root_fd: int | None = None) -> bool:
    rel = rel_parts(layout.root, layout.trace)
    if rel is None:
        return True
    opened = open_dir_confined(layout.root, rel, root_fd=root_fd)
    if isinstance(opened, Error):
        return True
    if opened.ok is not None:
        try:
            if _dir_contains_any(opened.ok, _CHILD_TELEMETRY_FILES):
                return True
        finally:
            os.close(opened.ok)
    return _has_sessions_entries(layout, root_fd=root_fd)


def _is_pure_refusal(
    layout: TrialLayout, result: SubprocessResult, *, root_fd: int | None = None
) -> Option[int]:
    code = result.returncode
    if code not in _SHIM_ERROR_CODES:
        return NOTHING
    expected = f"Trampoline refused execution (exit {code})"
    if result.stderr.strip() != expected or result.stdout.strip():
        return NOTHING
    return NOTHING if _has_child_telemetry(layout, root_fd=root_fd) else Some(code)


def _is_post_receipt_refusal(result: SubprocessResult) -> bool:
    return (
        result.returncode == 5
        and result.stderr.strip() == "Trampoline refused execution (exit 5)"
        and not result.stdout.strip()
    )


def inspect_shim_status(
    layout: TrialLayout,
    trial_id: str,
    plan: TrialPlan | None,
    auth_mode: TraceAuthMode,
    result: SubprocessResult,
    *,
    shim_staged: bool,
    log: FaultLog | None = None,
    root_fd: int | None = None,
) -> tuple[bool, Option[int]]:
    """Verify `shim-exec.json` against schema and staged plan; fail closed on missing/forged."""
    if not shim_staged:
        return True, NOTHING
    doc, absent = _read_receipt_json(layout, root_fd=root_fd)
    if doc is not None and _receipt_valid(doc, trial_id, plan, auth_mode):
        return (False, Some(5)) if _is_post_receipt_refusal(result) else (True, NOTHING)
    if absent:
        refusal = _is_pure_refusal(layout, result, root_fd=root_fd)
        if refusal.is_some():
            return False, refusal
    if log is not None:
        log.note("shim_receipt", "missing" if absent else "invalid")
    return (False, NOTHING) if result.timed_out else (False, Some(5))
