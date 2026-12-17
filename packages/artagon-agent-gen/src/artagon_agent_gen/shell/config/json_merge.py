"""Additive JSON object merger with strict unique-key parsing and JSONC refusal."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Literal, cast

from artagon_agent_gen.domain.config.strategy import AdditiveJsonObject
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.shims.parsing import DuplicateJsonKeyError, loads_json_unique_keys

type JsonTargetKind = Literal["json", "jsonc"]


def _reject_jsonc_target(rel_path: str, target_kind: JsonTargetKind) -> None:
    if target_kind == "jsonc" or rel_path.lower().endswith(".jsonc"):
        raise DomainError(
            "JSONC merge is unsupported; lossless comment preservation is unavailable",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.JSONC_MERGE_UNSUPPORTED,
        )


def _parse_existing_json_mapping(existing_bytes: bytes | None) -> dict[str, object]:
    if existing_bytes is None or not existing_bytes.strip():
        return {}
    try:
        text = existing_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise DomainError(
            "Existing JSON config file is not valid UTF-8",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.IO_CONFIG_ERROR,
        ) from exc
    if "\r" in text:
        raise DomainError(
            "Existing JSON config file contains forbidden CR/CRLF line endings",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.IO_CONFIG_ERROR,
        )
    try:
        parsed = loads_json_unique_keys(text)
    except (DuplicateJsonKeyError, ValueError, json.JSONDecodeError) as exc:
        raise DomainError(
            "Existing JSON config file is malformed or has duplicate keys",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.IO_CONFIG_ERROR,
        ) from exc
    if not isinstance(parsed, dict):
        raise DomainError(
            "Existing JSON config root must be a JSON object",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.IO_CONFIG_ERROR,
        )
    return cast("dict[str, object]", parsed)


def _descend_to_parent(
    root_doc: dict[str, object],
    parent_path: tuple[str, ...],
) -> dict[str, object]:
    current = root_doc
    for segment in parent_path:
        raw_child = current.get(segment)
        if raw_child is None:
            child: dict[str, object] = {}
            current[segment] = child
            current = child
            continue
        if not isinstance(raw_child, dict):
            raise DomainError(
                "Existing JSON managed key path parent is not an object",
                exit_code=ExitCode.IO_CONFIG,
                reason_code=ReasonCode.IO_CONFIG_ERROR,
            )
        current = cast("dict[str, object]", raw_child)
    return current


def _merge_leaf_object(
    parent: dict[str, object],
    leaf_key: str,
    managed_patch: Mapping[str, object],
    *,
    preserve_unmanaged: bool,
) -> None:
    raw_existing = parent.get(leaf_key)
    existing_leaf: dict[str, object] = {}
    if raw_existing is not None:
        if not isinstance(raw_existing, dict):
            raise DomainError(
                "Existing JSON managed key target is not an object",
                exit_code=ExitCode.IO_CONFIG,
                reason_code=ReasonCode.IO_CONFIG_ERROR,
            )
        existing_leaf = cast("dict[str, object]", raw_existing)

    combined = (
        {**existing_leaf, **dict(managed_patch)} if preserve_unmanaged else dict(managed_patch)
    )
    parent[leaf_key] = {k: combined[k] for k in sorted(combined)}


def apply_additive_json_merge(
    existing_bytes: bytes | None,
    managed_patch: Mapping[str, object],
    strategy: AdditiveJsonObject,
    *,
    rel_path: str = "",
    target_kind: JsonTargetKind = "json",
) -> bytes:
    """Merge managed_patch into existing JSON bytes along strategy.managed_key_path.

    Refuses JSONC targets fail-closed with ExitCode.IO_CONFIG / JSONC_MERGE_UNSUPPORTED.
    Always emits deterministic LF-only UTF-8 bytes.
    """
    _reject_jsonc_target(rel_path, target_kind)
    doc = _parse_existing_json_mapping(existing_bytes)
    parent = _descend_to_parent(doc, strategy.managed_key_path[:-1])
    _merge_leaf_object(
        parent,
        strategy.managed_key_path[-1],
        managed_patch,
        preserve_unmanaged=strategy.preserve_unmanaged,
    )
    rendered = json.dumps(doc, indent=2, sort_keys=strategy.sort_keys) + "\n"
    if "\r" in rendered:
        raise DomainError(
            "Merged JSON output contains forbidden CR line endings",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.IO_CONFIG_ERROR,
        )
    return rendered.encode("utf-8")


__all__ = [
    "JsonTargetKind",
    "apply_additive_json_merge",
]
