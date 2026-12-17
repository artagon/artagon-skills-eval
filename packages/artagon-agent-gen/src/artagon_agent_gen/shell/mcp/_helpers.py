"""Helper utilities for MCP CLI option parsing, policy scaffolding, leak scans, and schemas."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Final, Literal, assert_never

from pydantic import TypeAdapter

from artagon_agent_gen.domain.config.plan import ConfigPlan, PlannedFile
from artagon_agent_gen.domain.config.scope import (
    PinnedRootId,
    ProjectScope,
    UserScope,
    WriteDestination,
)
from artagon_agent_gen.domain.config.strategy import RefuseOverwrite
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import (
    ACTIVE_MCP_TARGETS,
    HarnessId,
    McpTargetId,
    parse_mcp_target_id,
)
from artagon_agent_gen.domain.mcp.bundle import McpBundleScope, McpBundleSpec
from artagon_agent_gen.domain.mcp.catalog import McpToolGroupsCatalog
from artagon_agent_gen.domain.mcp.fleet import DEFAULT_MCP_FLEET_POLICY, McpWorkspaceMarker
from artagon_agent_gen.domain.mcp.policy import McpPolicyPreset, McpPolicySpec
from artagon_agent_gen.domain.primitives import RawSafeRelPath, SafeRelPath
from artagon_agent_gen.ports.filesystem import ConfinedRoot, FilesystemPort
from artagon_agent_gen.shell.bootstrap import AppContext

DRAFT_2020_12_URI: Final[str] = "https://json-schema.org/draft/2020-12/schema"
type McpSchemaScope = Literal["bundle", "policy", "tool-groups"]

SNIPPET_MCP_PROVIDERS: Final[tuple[McpTargetId, ...]] = (
    HarnessId.KIMI,
    HarnessId.ANTIGRAVITY,
    HarnessId.COPILOT,
    HarnessId.GROK,
)

_HOME_PATH_LEAK_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:^|[\"'`\s=:])(?:/Users/[^/\"'\s]+|/home/[^/\"'\s]+|/opt/homebrew/|file://)"
)

_LEAK_PATHS: Final[tuple[str, ...]] = (
    ".mcp.json",
    ".mcp-policy.json",
    ".codex/config.toml",
    ".grok/config.toml",
    ".agents/mcp_config.json",
    ".kimi-code/mcp.json",
    ".claude/settings.json",
    ".claude/settings.local.json",
)
_PROJECT_LEAK_CANDIDATES: Final[tuple[SafeRelPath, ...]] = tuple(
    RawSafeRelPath(p) for p in _LEAK_PATHS
)


def parse_provider_tokens(
    raw_providers: Sequence[str] | None,
) -> tuple[McpTargetId, ...] | None:
    """Parse repeatable/comma-separated provider CLI tokens into unique McpTargetId tuple."""
    if not raw_providers:
        return None
    parsed: list[McpTargetId] = []
    for entry in raw_providers:
        for token in entry.split(","):
            cleaned = token.strip()
            if not cleaned:
                continue
            try:
                prov = parse_mcp_target_id(cleaned)
            except ValueError as exc:
                raise DomainError(
                    "Unknown or unsupported MCP provider target",
                    exit_code=ExitCode.VALIDATION,
                    reason_code=ReasonCode.UNKNOWN_TARGET,
                ) from exc
            if prov not in parsed:
                parsed.append(prov)
    return tuple(parsed) if parsed else None


def parse_preset_token(raw: str | None) -> McpPolicyPreset | None:
    """Parse optional CLI permission preset string into McpPolicyPreset."""
    if raw is None or not raw.strip():
        return None
    cleaned = raw.strip().lower()
    try:
        return McpPolicyPreset(cleaned)
    except ValueError as exc:
        raise DomainError(
            "Unknown MCP permission preset",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        ) from exc


def resolve_scope_and_root(
    *,
    is_global: bool,
    project: Path | None,
    output_root: Path | None,
    home_dir: Path,
    shared_permissions: bool = False,
    trust_policy: bool = False,
) -> tuple[McpBundleScope | None, Path]:
    """Resolve explicit CLI scope and target root directory, rejecting --global + --project."""
    if is_global and project is not None:
        raise DomainError(
            "Pass either --global or --project <dir>, not both",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    if project is not None:
        scope: McpBundleScope = ProjectScope(
            kind="project",
            shared_permissions=shared_permissions,
            trust_policy=trust_policy,
        )
        return scope, output_root if output_root is not None else project
    if is_global:
        return UserScope(kind="user"), output_root if output_root is not None else home_dir
    return None, output_root if output_root is not None else home_dir


def policy_rel_path_for_scope(scope: McpBundleScope) -> SafeRelPath:
    """Return canonical policy relative path under target root for user or project scope."""
    match scope:
        case UserScope():
            return RawSafeRelPath(".config/artagon/mcp-global-policy.json")
        case ProjectScope():
            return RawSafeRelPath(".mcp-policy.json")
    assert_never(scope)


def _marker_matches(root: ConfinedRoot, fs: FilesystemPort, marker: McpWorkspaceMarker) -> bool:
    return any(fs.read_regular_snapshot(root, rel).exists for rel in marker.any_files) or any(
        fs.list_regular_files(root, rel) for rel in marker.non_empty_dirs
    )


def detect_project_servers(
    root: ConfinedRoot,
    fs: FilesystemPort,
    markers: Sequence[McpWorkspaceMarker] = DEFAULT_MCP_FLEET_POLICY.workspace_markers,
) -> tuple[str, ...]:
    """Detect catalog-declared workspace markers via FilesystemPort for `mcp init --detect`."""
    detected: list[str] = []
    for marker in markers:
        name = str(marker.server)
        if name not in detected and _marker_matches(root, fs, marker):
            detected.append(name)
    return tuple(detected)


def build_init_policy_plan(
    scope: McpBundleScope,
    root_id: PinnedRootId,
    *,
    preset: McpPolicyPreset = McpPolicyPreset.DEVELOPER,
    providers: tuple[McpTargetId, ...] = (),
    detected_servers: Sequence[str] = (),
) -> tuple[McpPolicySpec, ConfigPlan]:
    """Construct a validated scaffolded McpPolicySpec and RefuseOverwrite ConfigPlan."""
    is_user = isinstance(scope, UserScope)
    base_servers = (
        ["agent-mail", "cao-ops", "context7", "duckduckgo", "arxiv"]
        if is_user
        else ["context7", "duckduckgo", *detected_servers]
    )
    payload: dict[str, object] = {
        "include": sorted(set(base_servers)),
        "preset": preset.value,
        "permissions": {},
    }
    if providers:
        payload["agents"] = [p.value for p in providers]
    policy = McpPolicySpec.model_validate(payload)
    text = json.dumps(payload, indent=2, sort_keys=False) + "\n"
    dest = WriteDestination(
        harness=(providers[0] if providers else ACTIVE_MCP_TARGETS[0]),
        surface="mcp",
        scope=scope,
        rel_path=policy_rel_path_for_scope(scope),
        root_id=root_id,
    )
    op = RefuseOverwrite(
        kind="refuse_overwrite", require_force=True, mode=(0o600 if is_user else 0o644)
    )
    planned = PlannedFile(
        destination=dest,
        operations=(op,),
        content=text,
        preview_content=text,
        is_secret_bearing=is_user,
    )
    return policy, ConfigPlan(files=(planned,))


def _should_scan_leak_candidate(
    rel: SafeRelPath,
    *,
    in_git: bool,
    tracked_set: frozenset[str],
    ci_mode: bool,
) -> bool:
    if in_git:
        return str(rel) in tracked_set
    return ci_mode and str(rel) != ".claude/settings.local.json"


def _file_has_home_path_leak(
    root: ConfinedRoot, rel: SafeRelPath, fs: FilesystemPort, home_str: str
) -> bool:
    snap = fs.read_regular_snapshot(root, rel)
    if not snap.exists or snap.content is None:
        return False
    text = snap.content.decode("utf-8", errors="replace")
    return _HOME_PATH_LEAK_RE.search(text) is not None or bool(
        home_str and home_str != "/" and home_str in text
    )


def scan_project_home_path_leaks(
    root: ConfinedRoot, project_dir: Path, ctx: AppContext, *, ci_mode: bool = False
) -> tuple[SafeRelPath, ...]:
    """Scan Git-tracked (or non-local in CI) project MCP files for home-path leaks via GitPort."""
    in_git = ctx.git.is_git_worktree(project_dir)
    tracked_set: frozenset[str] = (
        frozenset(str(p) for p in ctx.git.list_tracked_files(project_dir))
        if in_git
        else frozenset()
    )
    home_str = str(ctx.env.home_dir())
    return tuple(
        rel
        for rel in _PROJECT_LEAK_CANDIDATES
        if _should_scan_leak_candidate(rel, in_git=in_git, tracked_set=tracked_set, ci_mode=ci_mode)
        and _file_has_home_path_leak(root, rel, ctx.fs, home_str)
    )


def export_mcp_schema_dict(scope: McpSchemaScope = "bundle") -> dict[str, object]:
    """Export Draft 2020-12 JSON Schema dictionary for v2 MCP bundle, policy, or tool-groups."""
    match scope:
        case "bundle":
            schema = TypeAdapter(McpBundleSpec).json_schema(mode="validation", by_alias=True)
            title = "ArtagonMcpBundleSpec"
        case "policy":
            schema = TypeAdapter(McpPolicySpec).json_schema(mode="validation", by_alias=True)
            title = "ArtagonMcpPolicySpec"
        case "tool-groups":
            schema = TypeAdapter(McpToolGroupsCatalog).json_schema(mode="validation", by_alias=True)
            title = "ArtagonMcpToolGroupsCatalog"
        case _:
            assert_never(scope)
    return {**schema, "$schema": DRAFT_2020_12_URI, "title": title}


def export_mcp_schema(scope: McpSchemaScope = "bundle") -> str:
    """Serialize deterministic LF-only Draft 2020-12 JSON Schema for MCP models."""
    return json.dumps(export_mcp_schema_dict(scope), indent=2, sort_keys=True) + "\n"


__all__ = [
    "DRAFT_2020_12_URI",
    "SNIPPET_MCP_PROVIDERS",
    "McpSchemaScope",
    "build_init_policy_plan",
    "detect_project_servers",
    "export_mcp_schema",
    "export_mcp_schema_dict",
    "parse_preset_token",
    "parse_provider_tokens",
    "policy_rel_path_for_scope",
    "resolve_scope_and_root",
    "scan_project_home_path_leaks",
]
