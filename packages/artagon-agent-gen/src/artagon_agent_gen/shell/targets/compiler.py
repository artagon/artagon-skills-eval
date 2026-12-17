"""Deterministic v2 AgentBundle compiler, APFS/NFC collision check, and confined write/check."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Final

from artagon_agent_gen.domain.agents.spec import AgentBundle
from artagon_agent_gen.domain.config.drift import DriftReport
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import AgentTargetId, HarnessId
from artagon_agent_gen.domain.hooks.models import OperatorTrustContext
from artagon_agent_gen.domain.primitives import SafeRelPath, Sha256Hex
from artagon_agent_gen.ports.filesystem import (
    ConfinedRoot,
    ExistingFileSnapshot,
    FilesystemPort,
    WriteReport,
)
from artagon_agent_gen.ports.templates import TemplatePort
from artagon_agent_gen.shell.jinja import StrictJinjaTemplateAdapter
from artagon_agent_gen.shell.targets._shared import (
    CompiledArtifact,
    DiagnosticCode,
    ProjectionWarning,
)
from artagon_agent_gen.shell.targets._write_check import (
    check_compiled_artifacts,
    read_manifest_snapshots,
    write_compiled_artifacts,
)
from artagon_agent_gen.shell.targets.manifests import plan_manifest_sync_artifacts
from artagon_agent_gen.shell.targets.registry import (
    compile_agent_for_target,
    compile_bundle_extras_for_target,
)
from artagon_agent_gen.shims.paths import collision_key

#: Antigravity IDE delegates to the Antigravity CLI format, so both may emit one identical file.
_SHARED_FORMAT_TARGETS: Final[frozenset[HarnessId]] = frozenset(
    {HarnessId.ANTIGRAVITY, HarnessId.ANTIGRAVITY_IDE}
)


@dataclass(frozen=True, slots=True, kw_only=True)
class CompileResult:
    """Immutable deterministic output envelope of a v2 bundle compilation."""

    artifacts: tuple[CompiledArtifact, ...] = ()
    warnings: tuple[ProjectionWarning, ...] = ()

    def to_summary_dict(self) -> dict[str, object]:
        return {
            "artifacts": [art.to_summary_dict() for art in self.artifacts],
            "warnings": [warn.to_dict() for warn in self.warnings],
        }


def _coalesce_shared_format_artifacts(
    artifacts: Iterable[CompiledArtifact],
) -> list[CompiledArtifact]:
    """Drop byte-identical duplicates that Antigravity CLI and IDE emit to one shared path."""
    first_by_key: dict[tuple[int, int, str], CompiledArtifact] = {}
    kept: list[CompiledArtifact] = []
    for art in artifacts:
        key = collision_key(0, 0, str(art.rel_path))
        prior = first_by_key.get(key)
        if (
            prior is not None
            and frozenset((prior.target, art.target)) == _SHARED_FORMAT_TARGETS
            and prior.sha256 == art.sha256
            and prior.mode == art.mode
        ):
            continue
        _ = first_by_key.setdefault(key, art)
        kept.append(art)
    return kept


def _check_artifact_collisions(artifacts: Iterable[CompiledArtifact]) -> None:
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


def _enforce_strict_projections(
    warnings: tuple[ProjectionWarning, ...],
    *,
    strict_projections: bool,
    acknowledged_warnings: frozenset[DiagnosticCode],
) -> None:
    if not strict_projections:
        return
    unacked = [warn for warn in warnings if warn.code not in acknowledged_warnings]
    if unacked:
        raise DomainError(
            "Unacknowledged lossy projection diagnostic(s) under strict_projections",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )


def _compile_selected_agents(
    bundle: AgentBundle,
    *,
    target_filter: frozenset[AgentTargetId] | None,
    templates: TemplatePort,
    trust: OperatorTrustContext,
    bundle_sha256: Sha256Hex | None,
) -> tuple[list[CompiledArtifact], list[ProjectionWarning], list[AgentTargetId]]:
    artifacts: list[CompiledArtifact] = []
    warnings: list[ProjectionWarning] = []
    active_targets: list[AgentTargetId] = []
    seen_targets: set[AgentTargetId] = set()
    for spec in bundle.agents:
        for target in spec.targets:
            if target_filter is not None and target not in target_filter:
                continue
            out = compile_agent_for_target(
                spec,
                target,
                templates=templates,
                trust=trust,
                bundle_name=bundle.name,
                bundle_sha256=bundle_sha256,
            )
            artifacts.extend(out.artifacts)
            warnings.extend(out.warnings)
            if target not in seen_targets:
                seen_targets.add(target)
                active_targets.append(target)
    return artifacts, warnings, active_targets


def compile_bundle(
    bundle: AgentBundle,
    *,
    targets: Iterable[AgentTargetId] | None = None,
    sync_manifests: bool = False,
    strict_projections: bool = False,
    acknowledged_warnings: Iterable[DiagnosticCode] = (),
    templates: TemplatePort | None = None,
    trust: OperatorTrustContext | None = None,
    bundle_sha256: Sha256Hex | None = None,
    existing_snapshots: Mapping[SafeRelPath, ExistingFileSnapshot] | None = None,
) -> CompileResult:
    """Purely compile an AgentBundle across selected targets with APFS/NFC collision checks."""
    eff_templates: TemplatePort = StrictJinjaTemplateAdapter() if templates is None else templates
    eff_trust = OperatorTrustContext() if trust is None else trust
    target_filter = frozenset(targets) if targets is not None else None

    all_artifacts, all_warnings, active_targets = _compile_selected_agents(
        bundle,
        target_filter=target_filter,
        templates=eff_templates,
        trust=eff_trust,
        bundle_sha256=bundle_sha256,
    )
    for target in active_targets:
        extras = compile_bundle_extras_for_target(
            target,
            bundle,
            templates=eff_templates,
            trust=eff_trust,
        )
        all_artifacts.extend(extras.artifacts)
        all_warnings.extend(extras.warnings)
    if sync_manifests and existing_snapshots is not None:
        all_artifacts.extend(
            plan_manifest_sync_artifacts(bundle, tuple(all_artifacts), existing_snapshots)
        )
    unique_artifacts = _coalesce_shared_format_artifacts(all_artifacts)
    _check_artifact_collisions(unique_artifacts)
    sorted_artifacts = tuple(sorted(unique_artifacts, key=lambda item: str(item.rel_path)))
    warnings_tuple = tuple(all_warnings)
    _enforce_strict_projections(
        warnings_tuple,
        strict_projections=strict_projections,
        acknowledged_warnings=frozenset(acknowledged_warnings),
    )
    return CompileResult(artifacts=sorted_artifacts, warnings=warnings_tuple)


def write_compiled_bundle(
    result: CompileResult,
    root: ConfinedRoot,
    fs: FilesystemPort,
    *,
    expected_snapshots: Mapping[SafeRelPath, ExistingFileSnapshot] | None = None,
) -> WriteReport:
    """Atomically write compiled artifacts via FilesystemPort CAS, reporting partial progress."""
    return write_compiled_artifacts(
        result.artifacts,
        root,
        fs,
        expected_snapshots=expected_snapshots,
    )


def check_compiled_bundle(
    result: CompileResult,
    root: ConfinedRoot,
    fs: FilesystemPort,
) -> DriftReport:
    """Strictly read-only drift verification for compiled artifacts via FilesystemPort."""
    return check_compiled_artifacts(result.artifacts, root, fs)


__all__ = [
    "CompileResult",
    "check_compiled_bundle",
    "compile_bundle",
    "read_manifest_snapshots",
    "write_compiled_bundle",
]
