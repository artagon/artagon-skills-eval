"""O(S+R) pure reconciliation helpers for Codex stream/rollout reasoning traces."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable

from artagon_eval_core.shell.transcript.common import DecodedReasoning, ReasoningKind

__all__ = ["dedupe_rollout_reasoning", "index_rollout_text", "merge_codex_reasoning"]

type _TextKey = tuple[ReasoningKind, str]
type _RolloutBucket = tuple[list[int], list[int]]


def _merge_reasoning_pair(prev: DecodedReasoning, nxt: DecodedReasoning) -> DecodedReasoning:
    text = prev.text.or_else(nxt.text)
    kind: ReasoningKind = prev.kind if prev.text.is_some() else nxt.kind
    return DecodedReasoning(
        item_id=prev.item_id.or_else(nxt.item_id),
        kind=kind,
        text=text,
        encrypted_present=prev.encrypted_present or nxt.encrypted_present,
        source_format=prev.source_format,
    )


def dedupe_rollout_reasoning(items: tuple[DecodedReasoning, ...]) -> tuple[DecodedReasoning, ...]:
    """Preserve all distinct same-source reasoning occurrences (explicit IDs already upserted)."""
    return items


def _text_key(item: DecodedReasoning) -> _TextKey | None:
    return None if item.text.is_none() else (item.kind, str(item.text.value))


def _match_reasoning_ids(
    stream_items: tuple[DecodedReasoning, ...],
    rollout_len: int,
    out: list[DecodedReasoning],
    consumed: set[int],
) -> list[DecodedReasoning]:
    r_by_id: dict[str, deque[int]] = {}
    for i in range(rollout_len):
        if out[i].item_id.is_some():
            r_by_id.setdefault(str(out[i].item_id.value), deque()).append(i)
    unmatched: list[DecodedReasoning] = []
    for item in stream_items:
        hits = r_by_id.get(str(item.item_id.value)) if item.item_id.is_some() else None
        if hits:
            idx = hits.popleft()
            consumed.add(idx)
            out[idx] = _merge_reasoning_pair(out[idx], item)
        else:
            unmatched.append(item)
    return unmatched


def index_rollout_text(
    out: list[DecodedReasoning], rollout_len: int, consumed: set[int]
) -> dict[_TextKey, _RolloutBucket]:
    buckets: dict[_TextKey, _RolloutBucket] = {}
    for i in range(rollout_len):
        key = _text_key(out[i])
        if i in consumed or key is None:
            continue
        anon, named = buckets.setdefault(key, ([], []))
        (anon if out[i].item_id.is_none() else named).append(i)
    return buckets


def _index_stream_counts(unmatched: list[DecodedReasoning]) -> dict[_TextKey, tuple[int, int]]:
    counts: dict[_TextKey, list[int]] = {}
    for item in unmatched:
        key = _text_key(item)
        if key is None:
            continue
        pair = counts.setdefault(key, [0, 0])
        pair[0 if item.item_id.is_none() else 1] += 1
    return {k: (v[0], v[1]) for k, v in counts.items()}


def _pick_anon_partner(
    r_anon: list[int], r_named: list[int], s_counts: tuple[int, int], consumed: set[int]
) -> int | None:
    if len(r_anon) + len(r_named) != 1:
        return None
    s_anon, s_named = s_counts
    idx = r_anon[0] if r_anon else r_named[0]
    compat_stream = (s_anon + s_named) if r_anon else s_anon
    return idx if compat_stream == 1 and idx not in consumed else None


def _pick_text_partner(
    item: DecodedReasoning,
    bucket: _RolloutBucket | None,
    s_counts: tuple[int, int],
    consumed: set[int],
) -> int | None:
    if bucket is None:
        return None
    r_anon, r_named = bucket
    if item.item_id.is_none():
        return _pick_anon_partner(r_anon, r_named, s_counts, consumed)
    total_s = s_counts[0] + s_counts[1]
    return r_anon[0] if len(r_anon) == 1 and total_s == 1 and r_anon[0] not in consumed else None


def merge_codex_reasoning(
    rollout_items: tuple[DecodedReasoning, ...],
    stream_items: tuple[DecodedReasoning, ...],
    *,
    index_fn: Callable[
        [list[DecodedReasoning], int, set[int]], dict[_TextKey, _RolloutBucket]
    ] = index_rollout_text,
) -> tuple[DecodedReasoning, ...]:
    """Strict O(S+R) two-pass cross-source merge: exact IDs, then mutually unique text."""
    out = list(rollout_items)
    rollout_len = len(out)
    consumed: set[int] = set()
    unmatched = _match_reasoning_ids(stream_items, rollout_len, out, consumed)
    r_buckets = index_fn(out, rollout_len, consumed)
    s_counts = _index_stream_counts(unmatched)
    for item in unmatched:
        key = _text_key(item)
        idx = (
            _pick_text_partner(item, r_buckets.get(key), s_counts[key], consumed)
            if key is not None
            else None
        )
        if idx is not None:
            consumed.add(idx)
            out[idx] = _merge_reasoning_pair(out[idx], item)
        else:
            out.append(item)
    return tuple(out)
