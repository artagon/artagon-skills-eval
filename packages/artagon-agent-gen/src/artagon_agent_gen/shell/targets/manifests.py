"""Pure selective plugin manifest sync planner receiving pre-read snapshots ([SOL-12])."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import cast

from artagon_agent_gen.domain.agents.spec import AgentBundle
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import AgentTargetId, HarnessId
from artagon_agent_gen.domain.primitives import SafeRelPath
from artagon_agent_gen.ports.filesystem import ExistingFileSnapshot
from artagon_agent_gen.shell.targets._shared import CompiledArtifact, make_compiled_artifact
from artagon_agent_gen.shims.parsing import DuplicateJsonKeyError, loads_json_unique_keys


def manifest_sync_paths(bundle: AgentBundle) -> tuple[SafeRelPath, ...]:
    """Return the three selective plugin manifest relative paths eligible for sync."""
    cfg = bundle.manifest_sync
    return (
        cfg.claude_plugin_json,
        cfg.generic_plugin_json,
        cfg.copilot_plugin_json,
    )


def _lookup_snapshot(
    existing_snapshots: Mapping[SafeRelPath, ExistingFileSnapshot],
    rel_path: SafeRelPath,
) -> ExistingFileSnapshot | None:
    direct = existing_snapshots.get(rel_path)
    if direct is not None:
        return direct
    target_str = str(rel_path)
    for key, snap in existing_snapshots.items():
        if str(key) == target_str:
            return snap
    return None


def _parse_manifest_object(raw_bytes: bytes) -> dict[str, object]:
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise DomainError(
            "Existing plugin manifest is not valid UTF-8",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.SCHEMA_PARSE_ERROR,
        ) from exc
    if "\r" in text:
        raise DomainError(
            "Existing plugin manifest contains forbidden CR/CRLF line endings",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.SCHEMA_PARSE_ERROR,
        )
    try:
        parsed = loads_json_unique_keys(text)
    except (DuplicateJsonKeyError, ValueError, json.JSONDecodeError) as exc:
        raise DomainError(
            "Existing plugin manifest contains invalid JSON or duplicate keys",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.SCHEMA_PARSE_ERROR,
        ) from exc
    if not isinstance(parsed, dict):
        raise DomainError(
            "Existing plugin manifest root must be a JSON object",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.SCHEMA_PARSE_ERROR,
        )
    return dict(cast("Mapping[str, object]", parsed))


def _sync_single_manifest(
    existing_snapshots: Mapping[SafeRelPath, ExistingFileSnapshot],
    rel_path: SafeRelPath,
    agents_value: object,
    target: AgentTargetId,
    bundle_name: str,
) -> CompiledArtifact | None:
    snap = _lookup_snapshot(existing_snapshots, rel_path)
    if snap is None or not snap.exists or snap.content is None:
        return None
    updated = _parse_manifest_object(snap.content)
    updated["agents"] = agents_value
    rendered = json.dumps(updated, indent=2, ensure_ascii=False) + "\n"
    return make_compiled_artifact(
        rel_path=str(rel_path),
        text=rendered,
        target=target,
        agent=bundle_name,
    )


def plan_manifest_sync_artifacts(
    bundle: AgentBundle,
    artifacts: tuple[CompiledArtifact, ...],
    existing_snapshots: Mapping[SafeRelPath, ExistingFileSnapshot],
) -> tuple[CompiledArtifact, ...]:
    """Selectively sync ONLY 'agents' in Claude/Copilot manifests using pre-read snapshots.

    Performs zero disk I/O. Never creates missing manifests and never touches root plugin.json,
    .codex-plugin/plugin.json, .kimi-plugin/plugin.json, or kimi.plugin.json.
    """
    cfg = bundle.manifest_sync
    bundle_name = str(bundle.name)
    synced: list[CompiledArtifact] = []

    claude_paths = sorted(
        f"./{art.rel_path}"
        for art in artifacts
        if art.target is HarnessId.CLAUDE and str(art.rel_path).endswith(".md")
    )
    if claude_paths:
        claude_art = _sync_single_manifest(
            existing_snapshots,
            cfg.claude_plugin_json,
            claude_paths,
            HarnessId.CLAUDE,
            bundle_name,
        )
        if claude_art is not None:
            synced.append(claude_art)

    if any(art.target is HarnessId.COPILOT for art in artifacts):
        for rel_path in (cfg.generic_plugin_json, cfg.copilot_plugin_json):
            cop_art = _sync_single_manifest(
                existing_snapshots,
                rel_path,
                cfg.copilot_agents_dir,
                HarnessId.COPILOT,
                bundle_name,
            )
            if cop_art is not None:
                synced.append(cop_art)

    return tuple(synced)


__all__ = [
    "manifest_sync_paths",
    "plan_manifest_sync_artifacts",
]
