"""High-level shell facade for rule-gen/v2 validate, check, and transactional compile."""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from artagon_agent_gen.domain.config.drift import DriftReport
from artagon_agent_gen.domain.errors import ExitCode
from artagon_agent_gen.domain.templates.workspace_rules import (
    RenderedWorkspaceRuleFile,
    WorkspaceRuleBundle,
    WorkspaceRulePolicy,
    compile_workspace_rule_bundle_in_memory,
)
from artagon_agent_gen.shell._fs_ops import open_root_dirfd
from artagon_agent_gen.shell.loaders.rules import (
    load_workspace_rule_bundle,
    load_workspace_rule_policy,
)
from artagon_agent_gen.shell.templates._codex_engine import (
    CODEX_ENGINE_TIMEOUT_S,
    CodexEngineResult,
    verify_codex_execpolicies,
)
from artagon_agent_gen.shell.templates._workspace_rules_inventory import (
    build_workspace_rules_drift_report,
)
from artagon_agent_gen.shell.templates._workspace_rules_wal import (
    WalFaultHooks,
    apply_workspace_rules_transaction,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkspaceRulesValidateOutcome:
    """Read-only validation result for a rule-gen/v2 bundle and optional policy."""

    rendered: tuple[RenderedWorkspaceRuleFile, ...]
    codex_engine: CodexEngineResult

    @property
    def exit_code(self) -> ExitCode:
        return ExitCode.OK

    def to_dict(self) -> dict[str, object]:
        return {
            "ok": True,
            "exit_code": int(self.exit_code),
            "file_count": len(self.rendered),
            "files": [str(item.rel_path) for item in self.rendered],
            "codex_engine": self.codex_engine.to_dict(),
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkspaceRulesCheckOutcome:
    """Read-only workspace inventory, drift, and optional Codex engine check outcome."""

    rendered: tuple[RenderedWorkspaceRuleFile, ...]
    drift: DriftReport
    codex_engine: CodexEngineResult

    @property
    def exit_code(self) -> ExitCode:
        return self.drift.exit_code

    def to_dict(self) -> dict[str, object]:
        return {
            "ok": not self.drift.has_drift,
            "exit_code": int(self.exit_code),
            "file_count": len(self.rendered),
            "codex_engine": self.codex_engine.to_dict(),
            "drift": self.drift.to_dict(),
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkspaceRulesCompileOutcome:
    """Transactional compile result (or dry-run projection) for `--layout workspace`."""

    rendered: tuple[RenderedWorkspaceRuleFile, ...]
    written: tuple[str, ...]
    unchanged: tuple[str, ...]
    recovered_journal: bool
    dry_run: bool
    drift: DriftReport | None = None

    @property
    def exit_code(self) -> ExitCode:
        return ExitCode.OK

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "ok": True,
            "exit_code": int(self.exit_code),
            "dry_run": self.dry_run,
            "recovered_journal": self.recovered_journal,
            "written": list(self.written),
            "unchanged": list(self.unchanged),
            "files": [str(item.rel_path) for item in self.rendered],
        }
        if self.drift is not None:
            payload["drift"] = self.drift.to_dict()
        return payload


def _load_and_render_in_memory(
    bundle_path: Path,
    policy_path: Path | None,
) -> tuple[WorkspaceRuleBundle, WorkspaceRulePolicy | None, tuple[RenderedWorkspaceRuleFile, ...]]:
    bundle, bodies = load_workspace_rule_bundle(bundle_path)
    policy = load_workspace_rule_policy(policy_path) if policy_path is not None else None
    rendered = compile_workspace_rule_bundle_in_memory(bundle, bodies, policy=policy)
    return bundle, policy, rendered


def _codex_snapshots_from_rendered(
    rendered: Sequence[RenderedWorkspaceRuleFile],
) -> tuple[tuple[str, bytes], ...]:
    return tuple(
        (str(item.rel_path).rsplit("/", 1)[1], item.content.encode("utf-8"))
        for item in rendered
        if item.target_dir == ".codex/rules"
    )


def validate_workspace_rules(
    bundle_path: Path,
    *,
    policy_path: Path | None = None,
    codex_engine: bool = False,
    require_codex: bool = False,
    base_env: Mapping[str, str] | None = None,
    codex_bin: str | None = None,
    timeout_s: int = CODEX_ENGINE_TIMEOUT_S,
) -> WorkspaceRulesValidateOutcome:
    """Validate bundle, bodies, policy, and rendered payloads strictly in memory."""
    bundle, _, rendered = _load_and_render_in_memory(bundle_path, policy_path)
    engine_result = CodexEngineResult(status="not_requested")
    if codex_engine or require_codex:
        engine_result = verify_codex_execpolicies(
            bundle.exec_policies,
            _codex_snapshots_from_rendered(rendered),
            require_codex=require_codex,
            base_env={} if base_env is None else base_env,
            codex_bin=codex_bin,
            timeout_s=timeout_s,
        )
    return WorkspaceRulesValidateOutcome(rendered=rendered, codex_engine=engine_result)


def check_workspace_rules(
    bundle_path: Path,
    root: Path,
    *,
    policy_path: Path | None = None,
    codex_engine: bool = False,
    require_codex: bool = False,
    base_env: Mapping[str, str] | None = None,
    codex_bin: str | None = None,
    timeout_s: int = CODEX_ENGINE_TIMEOUT_S,
) -> WorkspaceRulesCheckOutcome:
    """Validate bundle/policy, scan shallow dirfd inventory, and optionally run Codex engine."""
    bundle, _, rendered = _load_and_render_in_memory(bundle_path, policy_path)
    root_fd, _ = open_root_dirfd(root)
    try:
        root_dev = os.fstat(root_fd).st_dev
        drift = build_workspace_rules_drift_report(root_fd, root_dev, rendered)
    finally:
        os.close(root_fd)
    if drift.has_drift:
        status = "skipped_static_failed" if (codex_engine or require_codex) else "not_requested"
        return WorkspaceRulesCheckOutcome(
            rendered=rendered,
            drift=drift,
            codex_engine=CodexEngineResult(status=status),
        )
    engine_result = CodexEngineResult(status="not_requested")
    if codex_engine or require_codex:
        engine_result = verify_codex_execpolicies(
            bundle.exec_policies,
            _codex_snapshots_from_rendered(rendered),
            require_codex=require_codex,
            base_env={} if base_env is None else base_env,
            codex_bin=codex_bin,
            timeout_s=timeout_s,
        )
    return WorkspaceRulesCheckOutcome(
        rendered=rendered,
        drift=drift,
        codex_engine=engine_result,
    )


def compile_workspace_rules(
    bundle_path: Path,
    root: Path,
    *,
    policy_path: Path | None = None,
    dry_run: bool = False,
    fault_hooks: WalFaultHooks | None = None,
) -> WorkspaceRulesCompileOutcome:
    """Validate 100% in memory, then commit atomically via WAL journal inside confined root."""
    _, _, rendered = _load_and_render_in_memory(bundle_path, policy_path)
    root_fd, _ = open_root_dirfd(root)
    try:
        root_dev = os.fstat(root_fd).st_dev
        if dry_run:
            drift = build_workspace_rules_drift_report(root_fd, root_dev, rendered)
            drifted_paths = {str(entry.rel_path) for entry in drift.entries}
            unchanged = tuple(
                str(item.rel_path) for item in rendered if str(item.rel_path) not in drifted_paths
            )
            return WorkspaceRulesCompileOutcome(
                rendered=rendered,
                written=(),
                unchanged=unchanged,
                recovered_journal=False,
                dry_run=True,
                drift=drift,
            )
        wal = apply_workspace_rules_transaction(
            root_fd,
            root_dev,
            rendered,
            fault_hooks=fault_hooks,
        )
    finally:
        os.close(root_fd)
    return WorkspaceRulesCompileOutcome(
        rendered=rendered,
        written=wal.written,
        unchanged=wal.unchanged,
        recovered_journal=wal.recovered_journal,
        dry_run=False,
    )


__all__ = [
    "WorkspaceRulesCheckOutcome",
    "WorkspaceRulesCompileOutcome",
    "WorkspaceRulesValidateOutcome",
    "check_workspace_rules",
    "compile_workspace_rules",
    "validate_workspace_rules",
]
