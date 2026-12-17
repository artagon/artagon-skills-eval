"""Shared confined compilation, directory confinement, and target-parsing helpers for CLI."""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Final

import typer

from artagon_agent_gen.cli.app import extract_root_trust_flags
from artagon_agent_gen.cli.trust import build_operator_trust
from artagon_agent_gen.domain.agents.spec import AgentBundle
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import AgentTargetId, HarnessId, parse_harness_id
from artagon_agent_gen.domain.hooks.models import OperatorTrustContext
from artagon_agent_gen.domain.primitives import RawSafeRelPath, SafeRelPath
from artagon_agent_gen.ports.filesystem import ExistingFileSnapshot, WriteEntry
from artagon_agent_gen.shell._fs_ops import descend_dir
from artagon_agent_gen.shell.bootstrap import AppContext, build_app_context, open_confined_root
from artagon_agent_gen.shell.fs import DirFdConfinedRoot
from artagon_agent_gen.shell.jinja import StrictJinjaTemplateAdapter
from artagon_agent_gen.shell.loaders.agents import load_agent_bundle
from artagon_agent_gen.shell.targets._shared import CompiledArtifact, ProjectionWarning
from artagon_agent_gen.shell.targets.compiler import (
    CompileResult,
    compile_bundle,
    read_manifest_snapshots,
)
from artagon_agent_gen.shell.targets.registry import (
    AnyAgentTargetId,
    ExtendedOnlyAgentTarget,
    compile_agent_for_target,
    compile_bundle_extras_for_target,
)
from artagon_agent_gen.shims.paths import collision_key, validate_safe_rel_path

type LoadedCompileTuple = tuple[
    AgentBundle,
    tuple[AnyAgentTargetId, ...] | None,
    CompileResult,
    dict[SafeRelPath, ExistingFileSnapshot] | None,
]

ACTIVE_AGENT_TARGET_MAP: Final[Mapping[HarnessId, AgentTargetId]] = MappingProxyType(
    {
        HarnessId.CLAUDE: HarnessId.CLAUDE,
        HarnessId.CODEX: HarnessId.CODEX,
        HarnessId.COPILOT: HarnessId.COPILOT,
        HarnessId.ANTIGRAVITY: HarnessId.ANTIGRAVITY,
        HarnessId.KIMI: HarnessId.KIMI,
        HarnessId.OPENCODE: HarnessId.OPENCODE,
        HarnessId.GEMINI: HarnessId.GEMINI,
        HarnessId.NTM: HarnessId.NTM,
        HarnessId.CAO: HarnessId.CAO,
    }
)
EXTENDED_AGENT_TARGET_MAP: Final[Mapping[HarnessId, ExtendedOnlyAgentTarget]] = MappingProxyType(
    {HarnessId.CURSOR: HarnessId.CURSOR, HarnessId.ANTIGRAVITY_IDE: HarnessId.ANTIGRAVITY_IDE}
)


def _resolve_one_agent_target(token: str) -> AnyAgentTargetId:
    try:
        resolved = parse_harness_id(token)
    except ValueError as exc:
        raise DomainError(
            "Unknown or unsupported agent target",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.UNKNOWN_TARGET,
        ) from exc
    if resolved in ACTIVE_AGENT_TARGET_MAP:
        return ACTIVE_AGENT_TARGET_MAP[resolved]
    if resolved in EXTENDED_AGENT_TARGET_MAP:
        return EXTENDED_AGENT_TARGET_MAP[resolved]
    raise DomainError(
        "Harness is not an active agent compilation target",
        exit_code=ExitCode.VALIDATION,
        reason_code=ReasonCode.UNKNOWN_TARGET,
    )


def parse_agent_targets(raw: str | None) -> tuple[AnyAgentTargetId, ...] | None:
    """Parse a comma-separated agent target filter into unique active or extended targets."""
    if raw is None or not raw.strip():
        return None
    parsed: list[AnyAgentTargetId] = []
    for token in raw.split(","):
        cleaned = token.strip()
        if not cleaned:
            continue
        target = _resolve_one_agent_target(cleaned)
        if target not in parsed:
            parsed.append(target)
    return tuple(parsed) if parsed else None


def build_cli_trust(
    ctx: typer.Context,
    *,
    allow_python_dsl: bool = False,
    allow_bundled_hooks: bool = False,
    allow_project_stdio_mcp: bool = False,
) -> tuple[AppContext, OperatorTrustContext]:
    """Merge root and subcommand fail-closed trust flags into AppContext & OperatorTrustContext."""
    root_flags = extract_root_trust_flags(ctx)
    dsl = bool(root_flags.trust_python_dsl or allow_python_dsl)
    hooks = bool(root_flags.trust_bundled_hooks or allow_bundled_hooks)
    stdio = bool(root_flags.trust_project_stdio_mcp or allow_project_stdio_mcp)
    app_ctx = build_app_context(
        trust_python_dsl=dsl, trust_bundled_hooks=hooks, trust_project_stdio_mcp=stdio
    )
    return app_ctx, build_operator_trust(
        trust_bundled_hooks=hooks, trust_project_stdio_mcp=stdio, trust_dynamic_dsl=dsl
    )


def split_existing_ancestor(path: Path) -> tuple[Path, tuple[str, ...]]:
    """Split path into its nearest existing (or symlink) ancestor and remaining segments."""
    cur = Path(os.path.abspath(path))
    tail: list[str] = []
    while not cur.exists() and not cur.is_symlink():
        parent = cur.parent
        if parent == cur:
            break
        tail.append(cur.name)
        cur = parent
    return cur, tuple(reversed(tail))


def _validate_tail_path(parts: tuple[str, ...]) -> SafeRelPath:
    try:
        return RawSafeRelPath(validate_safe_rel_path("/".join(parts)))
    except ValueError as exc:
        raise DomainError(
            "Output path contains invalid relative segments",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
        ) from exc


def ensure_confined_dir(output_dir: Path, app_ctx: AppContext) -> None:
    """Create missing output directory segments safely via dir_fd O_NOFOLLOW confinement."""
    base_dir, tail = split_existing_ancestor(output_dir)
    if not tail:
        return
    _ = _validate_tail_path(tail)
    with open_confined_root(app_ctx, base_dir, writable=True) as root:
        if not isinstance(root, DirFdConfinedRoot):
            raise DomainError(
                "Incompatible ConfinedRoot implementation for directory creation",
                exit_code=ExitCode.IO_CONFIG,
                reason_code=ReasonCode.IO_CONFIG_ERROR,
            )
        created_fd = descend_dir(root.require_fd(), root.root_id.dev, tail, create=True)
        if created_fd is not None:
            os.close(created_fd)


def write_confined_file(
    output_path: Path, payload: bytes, app_ctx: AppContext, *, mode: int = 0o644
) -> None:
    """Atomically write a single file via ConfinedRoot, safely creating missing parent dirs."""
    parent_base, parent_tail = split_existing_ancestor(output_path.parent)
    rel_path = _validate_tail_path((*parent_tail, output_path.name))
    with open_confined_root(app_ctx, parent_base, writable=True) as root:
        _ = app_ctx.fs.write_atomic_cas(
            root, WriteEntry(rel_path=rel_path, payload=payload, mode=mode)
        )


def _assert_no_collisions(artifacts: Iterable[CompiledArtifact]) -> None:
    seen: set[tuple[int, int, str]] = set()
    for art in artifacts:
        key = collision_key(0, 0, str(art.rel_path))
        if key in seen:
            raise DomainError(
                "APFS/NFC or duplicate output artifact path collision detected",
                exit_code=ExitCode.PATH_SAFETY,
                reason_code=ReasonCode.PATH_COLLISION,
            )
        seen.add(key)


def _merge_extended_targets(
    base: CompileResult,
    loaded: AgentBundle,
    extended_targets: tuple[ExtendedOnlyAgentTarget, ...],
    *,
    strict_projections: bool,
    trust: OperatorTrustContext,
) -> CompileResult:
    artifacts: list[CompiledArtifact] = list(base.artifacts)
    warnings: list[ProjectionWarning] = list(base.warnings)
    templates = StrictJinjaTemplateAdapter()
    for spec in loaded.agents:
        for ext in extended_targets:
            out = compile_agent_for_target(
                spec, ext, templates=templates, trust=trust, bundle_name=loaded.name
            )
            artifacts.extend(out.artifacts)
            warnings.extend(out.warnings)
    for ext in extended_targets:
        extras = compile_bundle_extras_for_target(ext, loaded, templates=templates, trust=trust)
        artifacts.extend(extras.artifacts)
        warnings.extend(extras.warnings)
    _assert_no_collisions(artifacts)
    warn_tuple = tuple(warnings)
    if strict_projections and warn_tuple:
        raise DomainError(
            "Unacknowledged lossy projection diagnostic(s) under strict_projections",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )
    return CompileResult(
        artifacts=tuple(sorted(artifacts, key=lambda item: str(item.rel_path))),
        warnings=warn_tuple,
    )


def _split_selected_targets(
    selected: tuple[AnyAgentTargetId, ...] | None,
) -> tuple[tuple[AgentTargetId, ...] | None, tuple[ExtendedOnlyAgentTarget, ...]]:
    if selected is None:
        return None, ()
    active_ids: tuple[AgentTargetId, ...] = tuple(
        ACTIVE_AGENT_TARGET_MAP[t] for t in selected if t in ACTIVE_AGENT_TARGET_MAP
    )
    ext_ids: tuple[ExtendedOnlyAgentTarget, ...] = tuple(
        EXTENDED_AGENT_TARGET_MAP[t] for t in selected if t in EXTENDED_AGENT_TARGET_MAP
    )
    return active_ids, ext_ids


def load_and_compile_agents(
    spec: str,
    *,
    targets: str | None,
    output_dir: Path | None,
    sync_manifests: bool,
    strict_projections: bool,
    app_ctx: AppContext,
    trust: OperatorTrustContext,
) -> LoadedCompileTuple:
    """Load a v2 AgentBundle, read optional manifest snapshots, and compile deterministically."""
    loaded = load_agent_bundle(spec, trust_python_dsl=app_ctx.trust_python_dsl, fs=app_ctx.fs)
    selected = parse_agent_targets(targets)
    snapshots: dict[SafeRelPath, ExistingFileSnapshot] | None = None
    if (
        sync_manifests
        and output_dir is not None
        and (output_dir.exists() or output_dir.is_symlink())
    ):
        with open_confined_root(app_ctx, output_dir, writable=False) as root:
            snapshots = read_manifest_snapshots(root, app_ctx.fs, loaded)
    active_ids, ext_ids = _split_selected_targets(selected)
    base = (
        CompileResult()
        if active_ids == ()
        else compile_bundle(
            loaded,
            targets=active_ids,
            sync_manifests=sync_manifests,
            strict_projections=strict_projections,
            trust=trust,
            existing_snapshots=snapshots,
        )
    )
    result = (
        _merge_extended_targets(
            base, loaded, ext_ids, strict_projections=strict_projections, trust=trust
        )
        if ext_ids
        else base
    )
    return loaded, selected, result, snapshots


__all__ = [
    "ACTIVE_AGENT_TARGET_MAP",
    "EXTENDED_AGENT_TARGET_MAP",
    "build_cli_trust",
    "ensure_confined_dir",
    "load_and_compile_agents",
    "parse_agent_targets",
    "split_existing_ancestor",
    "write_confined_file",
]
