"""Immutable outcome DTOs for MCP planning, sync, drift checks, init, and permissions."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from artagon_agent_gen.domain.config.drift import DriftReport
from artagon_agent_gen.domain.config.plan import ConfigPlan
from artagon_agent_gen.domain.errors import ExitCode
from artagon_agent_gen.domain.harnesses.ids import McpTargetId
from artagon_agent_gen.domain.mcp.bundle import McpBundleScope
from artagon_agent_gen.domain.mcp.permissions import ResolvedMcpPermissions
from artagon_agent_gen.domain.mcp.policy import McpPolicySpec
from artagon_agent_gen.domain.primitives import SafeRelPath
from artagon_agent_gen.ports.filesystem import ExistingFileSnapshot, WriteReport
from artagon_agent_gen.shell.mcp._state_ledger import PruneReport


@dataclass(frozen=True, slots=True, kw_only=True)
class McpPlanOutcome:
    """Immutable planned MCP synchronization state with pre-read CAS snapshots."""

    scope: McpBundleScope
    providers: tuple[McpTargetId, ...]
    effective_servers: tuple[str, ...]
    plan: ConfigPlan
    snapshots: Mapping[SafeRelPath, ExistingFileSnapshot]
    resolved_permissions: Mapping[McpTargetId, ResolvedMcpPermissions]
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "scope": self.scope.model_dump(mode="json"),
            "providers": [p.value for p in self.providers],
            "effective_servers": list(self.effective_servers),
            "files": [str(f.destination.rel_path) for f in self.plan.files],
            "warnings": list(self.warnings),
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class McpSyncOutcome:
    """Structured result of executing or dry-running an MCP sync."""

    planned: McpPlanOutcome
    report: WriteReport
    dry_run: bool
    changes: DriftReport | None = None
    prune: PruneReport | None = None

    def to_dict(self) -> dict[str, object]:
        extra: dict[str, object] = {} if self.prune is None else {"prune": self.prune.to_dict()}
        return {
            **extra,
            "plan": self.planned.to_dict(),
            "written": [str(p) for p in self.report.written],
            "unchanged": [str(p) for p in self.report.unchanged],
            "failed_at": None if self.report.failed_at is None else str(self.report.failed_at),
            "dry_run": self.dry_run,
            "previews": (
                {str(f.destination.rel_path): f.preview_content for f in self.planned.plan.files}
                if self.dry_run
                else {}
            ),
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class McpCheckOutcome:
    """Read-only drift and home-path leak check outcome."""

    planned: McpPlanOutcome
    drift: DriftReport
    home_path_leaks: tuple[SafeRelPath, ...] = ()
    stat: Mapping[str, object] | None = None

    @property
    def exit_code(self) -> ExitCode:
        return ExitCode.POLICY if self.home_path_leaks else self.drift.exit_code

    @property
    def clean(self) -> bool:
        return not self.home_path_leaks and not self.drift.has_drift

    def to_dict(self) -> dict[str, object]:
        extra: dict[str, object] = {} if self.stat is None else {"stat": dict(self.stat)}
        return {
            **extra,
            "clean": self.clean,
            "exit_code": int(self.exit_code),
            "drift": self.drift.to_dict(),
            "home_path_leaks": [str(p) for p in self.home_path_leaks],
            "warnings": list(self.planned.warnings),
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class McpInitOutcome:
    """Result of scaffolding an MCP policy file via RefuseOverwrite."""

    policy: McpPolicySpec
    rel_path: SafeRelPath
    preview: str
    report: WriteReport
    dry_run: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class McpPermissionsOutcome:
    """Resolved per-provider permissions and advisory snippets."""

    resolved: Mapping[McpTargetId, ResolvedMcpPermissions]
    snippets: Mapping[McpTargetId, str]
    warnings: tuple[str, ...] = ()


__all__ = [
    "McpCheckOutcome",
    "McpInitOutcome",
    "McpPermissionsOutcome",
    "McpPlanOutcome",
    "McpSyncOutcome",
]
