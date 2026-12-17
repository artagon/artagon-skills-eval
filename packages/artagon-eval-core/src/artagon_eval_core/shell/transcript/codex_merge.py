"""O(S+R) pure reconciliation helpers for Codex stream/rollout tool calls and reasoning."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

from rpds import HashTrieMap

from artagon_eval_core.domain.primitives import RedactedJsonValue
from artagon_eval_core.domain.trace_models import ToolCallStatus
from artagon_eval_core.shell.transcript import codex_merge_reasoning as _crm
from artagon_eval_core.shell.transcript.codex_merge_reasoning import dedupe_rollout_reasoning
from artagon_eval_core.shell.transcript.common import (
    DecodedReasoning,
    DecodedToolCall,
    DecodedUsage,
)

__all__ = [
    "dedupe_rollout_reasoning",
    "merge_codex_reasoning",
    "merge_codex_usage",
    "reconcile_codex_tool_calls",
]

_SHELL_TOOLS: Final[frozenset[str]] = frozenset(("shell", "exec", "exec_command", "local_shell"))
_STATUS_RANK: Final[Mapping[ToolCallStatus, int]] = MappingProxyType(
    {"unknown": 0, "ok": 1, "error": 2}
)


def _merge_status(left: ToolCallStatus, right: ToolCallStatus) -> ToolCallStatus:
    return left if _STATUS_RANK[left] >= _STATUS_RANK[right] else right


def _merge_call_pair(rollout: DecodedToolCall, stream: DecodedToolCall) -> DecodedToolCall:
    """Keep canonical rollout id/name while preserving known errors and missing details."""
    return DecodedToolCall(
        tool_use_id=rollout.tool_use_id.or_else(stream.tool_use_id),
        tool_name=rollout.tool_name,
        status=_merge_status(rollout.status, stream.status),
        arguments=rollout.arguments if rollout.arguments is not None else stream.arguments,
        result_summary=rollout.result_summary.or_else(stream.result_summary),
    )


def _ids_compatible(rollout: DecodedToolCall, stream: DecodedToolCall) -> bool:
    """True unless both calls carry distinct non-`item_*` canonical call IDs."""
    if rollout.tool_use_id.is_none() or stream.tool_use_id.is_none():
        return True
    r_id, s_id = str(rollout.tool_use_id.value), str(stream.tool_use_id.value)
    return r_id == s_id or s_id.startswith("item_") or r_id.startswith("item_")


def _tool_bucket(tool_name: str) -> tuple[str, str]:
    return ("shell", "") if tool_name in _SHELL_TOOLS else ("tool", tool_name)


def _freeze_arg(value: RedactedJsonValue) -> object:
    """Convert frozen `RedactedJsonValue` to a hashable key for O(1) dict indexing."""
    if isinstance(value, HashTrieMap):
        return ("M", tuple(sorted((k, _freeze_arg(v)) for k, v in value.items())))
    if isinstance(value, tuple):
        return ("T", tuple(_freeze_arg(item) for item in value))
    return ("S", type(value).__name__, value)


def _match_exact_ids(
    stream_calls: tuple[DecodedToolCall, ...],
    rollout_len: int,
    out: list[DecodedToolCall],
    matched_r: set[int],
) -> list[DecodedToolCall]:
    """Pass 1 (strict O(S+R)): reserve ALL unique exact `tool_use_id` matches first."""
    r_by_id: dict[str, list[int]] = {}
    for i in range(rollout_len):
        if out[i].tool_use_id.is_some():
            r_by_id.setdefault(str(out[i].tool_use_id.value), []).append(i)
    pending: list[DecodedToolCall] = []
    for sc in stream_calls:
        hits = r_by_id.get(str(sc.tool_use_id.value), ()) if sc.tool_use_id.is_some() else ()
        if len(hits) == 1 and hits[0] not in matched_r:
            matched_r.add(hits[0])
            out[hits[0]] = _merge_call_pair(out[hits[0]], sc)
        else:
            pending.append(sc)
    return pending


def _arg_key(call: DecodedToolCall) -> object | None:
    if call.arguments is None:
        return None
    return (_tool_bucket(call.tool_name), _freeze_arg(call.arguments))


def _build_rollout_arg_index(
    out: list[DecodedToolCall], rollout_len: int, matched_r: set[int]
) -> dict[object, list[int]]:
    index: dict[object, list[int]] = {}
    for i in range(rollout_len):
        key = _arg_key(out[i])
        if i not in matched_r and key is not None:
            index.setdefault(key, []).append(i)
    return index


def _unique_arg_hit(
    sc: DecodedToolCall,
    candidates: list[int],
    out: list[DecodedToolCall],
    matched_r: set[int],
) -> int | None:
    compat = [i for i in candidates if i not in matched_r and _ids_compatible(out[i], sc)]
    return compat[0] if len(compat) == 1 else None


def _match_unique_args(
    pending: list[DecodedToolCall],
    rollout_len: int,
    out: list[DecodedToolCall],
    matched_r: set[int],
) -> list[DecodedToolCall]:
    """Pass 2 (strict O(S+R)): pair mutually unique compatible tool+argument calls."""
    r_by_key = _build_rollout_arg_index(out, rollout_len, matched_r)
    s_keys = [_arg_key(sc) for sc in pending]
    s_counts = Counter(k for k in s_keys if k is not None)
    still: list[DecodedToolCall] = []
    for sc, key in zip(pending, s_keys, strict=True):
        hit = (
            None
            if key is None or s_counts[key] != 1
            else _unique_arg_hit(sc, r_by_key.get(key, []), out, matched_r)
        )
        if hit is not None:
            matched_r.add(hit)
            out[hit] = _merge_call_pair(out[hit], sc)
        else:
            still.append(sc)
    return still


def _shell_pair_compatible(rollout: DecodedToolCall, stream: DecodedToolCall) -> bool:
    """Allow singleton shell pairing without attaching failures to conflicting commands."""
    if not _ids_compatible(rollout, stream):
        return False
    same_or_missing_args = (
        rollout.arguments is None
        or stream.arguments is None
        or rollout.arguments == stream.arguments
    )
    return same_or_missing_args or (rollout.status == "unknown" and stream.status != "error")


def _pair_unique_shell_fallback(
    rollout_len: int,
    out: list[DecodedToolCall],
    matched_r: set[int],
    pending_s: list[DecodedToolCall],
) -> None:
    rem_r = [
        i for i in range(rollout_len) if i not in matched_r and out[i].tool_name in _SHELL_TOOLS
    ]
    rem_s = [j for j, sc in enumerate(pending_s) if sc.tool_name in _SHELL_TOOLS]
    if (
        len(rem_r) == 1
        and len(rem_s) == 1
        and _shell_pair_compatible(out[rem_r[0]], pending_s[rem_s[0]])
    ):
        out[rem_r[0]] = _merge_call_pair(out[rem_r[0]], pending_s[rem_s[0]])
        _ = pending_s.pop(rem_s[0])


def reconcile_codex_tool_calls(
    stream_calls: tuple[DecodedToolCall, ...], rollout_calls: tuple[DecodedToolCall, ...]
) -> tuple[DecodedToolCall, ...]:
    """O(S+R) three-pass reconciliation: exact IDs, tool+arg index, safe shell singleton."""
    if not rollout_calls:
        return stream_calls
    if not stream_calls:
        return rollout_calls
    out = list(rollout_calls)
    rollout_len = len(out)
    matched_r: set[int] = set()
    after_ids = _match_exact_ids(stream_calls, rollout_len, out, matched_r)
    pending_s = _match_unique_args(after_ids, rollout_len, out, matched_r)
    _pair_unique_shell_fallback(rollout_len, out, matched_r, pending_s)
    out.extend(pending_s)
    return tuple(out)


_index_rollout_text = _crm.index_rollout_text


def merge_codex_reasoning(
    rollout_items: tuple[DecodedReasoning, ...], stream_items: tuple[DecodedReasoning, ...]
) -> tuple[DecodedReasoning, ...]:
    """Strict O(S+R) two-pass cross-source merge: exact IDs, then mutually unique text."""
    return _crm.merge_codex_reasoning(rollout_items, stream_items, index_fn=_index_rollout_text)


def merge_codex_usage(primary: DecodedUsage, fallback: DecodedUsage) -> DecodedUsage:
    """Field-wise merge: keep primary stream usage and fill absent fields from rollout."""
    return DecodedUsage(
        input_tokens=primary.input_tokens.or_else(fallback.input_tokens),
        output_tokens=primary.output_tokens.or_else(fallback.output_tokens),
        cache_read_tokens=primary.cache_read_tokens.or_else(fallback.cache_read_tokens),
        reasoning_tokens=primary.reasoning_tokens.or_else(fallback.reasoning_tokens),
        cost_usd=primary.cost_usd.or_else(fallback.cost_usd),
    )
