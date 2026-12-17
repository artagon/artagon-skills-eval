"""Confined CLI-support parsing and read-only directory drift helpers for shell/hooks."""

from __future__ import annotations

import os
from pathlib import Path

from artagon_agent_gen.domain.config.drift import DriftEntry, DriftKind, DriftReport
from artagon_agent_gen.domain.config.scope import ConfigScope, ProjectScope, UserScope
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import HarnessId, parse_harness_id
from artagon_agent_gen.domain.hooks.models import OperatorTrustContext
from artagon_agent_gen.domain.hooks.policy_routing import PolicyRouting
from artagon_agent_gen.shell.bootstrap import AppContext, open_confined_root
from artagon_agent_gen.shell.hooks.compiler import (
    HookCompileResult,
    check_hook_bundle,
    compile_hook_bundle,
)
from artagon_agent_gen.shell.loaders.hooks_templates import load_hook_bundle_with_sha256


def parse_harness_targets_csv(raw: str | None) -> tuple[HarnessId, ...] | None:
    """Parse a comma-separated list of harness IDs or aliases into unique HarnessId values."""
    if raw is None or not raw.strip():
        return None
    parsed: list[HarnessId] = []
    for token in raw.split(","):
        cleaned = token.strip()
        if not cleaned:
            continue
        try:
            resolved = parse_harness_id(cleaned)
        except ValueError as exc:
            raise DomainError(
                "Unknown target harness identifier",
                exit_code=ExitCode.VALIDATION,
                reason_code=ReasonCode.UNKNOWN_TARGET,
            ) from exc
        if resolved not in parsed:
            parsed.append(resolved)
    return tuple(parsed) if parsed else None


def parse_config_scope(raw: str) -> ConfigScope:
    """Parse a CLI scope token ('project' or 'user') into a typed ConfigScope."""
    cleaned = raw.strip().lower()
    if cleaned == "project":
        return ProjectScope(kind="project")
    if cleaned == "user":
        return UserScope(kind="user")
    raise DomainError(
        "Unsupported scope; expected 'project' or 'user'",
        exit_code=ExitCode.VALIDATION,
        reason_code=ReasonCode.VALIDATION_FAILED,
    )


def _nearest_existing_ancestor(path: Path) -> Path:
    cur = Path(os.path.abspath(path))
    while not cur.exists() and not cur.is_symlink():
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    return cur


def load_and_compile_hooks(
    spec: Path,
    *,
    targets: str | None,
    scope: str,
    app_ctx: AppContext,
    trust: OperatorTrustContext,
    routing: PolicyRouting | None = None,
) -> HookCompileResult:
    """Load a confined HookBundle with SHA-256 and compile across selected targets."""
    bundle, digest = load_hook_bundle_with_sha256(spec, fs=app_ctx.fs)
    return compile_hook_bundle(
        bundle,
        targets=parse_harness_targets_csv(targets),
        scope=parse_config_scope(scope),
        trust=trust,
        bundle_sha256=digest,
        routing=routing,
    )


def check_hooks_in_dir(
    result: HookCompileResult,
    output_dir: Path,
    app_ctx: AppContext,
) -> DriftReport:
    """Strictly read-only drift check for compiled hook artifacts against output_dir."""
    if not output_dir.exists() and not output_dir.is_symlink():
        with open_confined_root(app_ctx, _nearest_existing_ancestor(output_dir), writable=False):
            pass
        missing = tuple(
            DriftEntry(
                rel_path=art.rel_path,
                kind=DriftKind.MISSING,
                is_secret_bearing=art.is_secret_bearing,
                expected_sha256=art.sha256,
                expected_mode=art.mode,
            )
            for art in result.files
        )
        return DriftReport(entries=missing)
    with open_confined_root(app_ctx, output_dir, writable=False) as root:
        return check_hook_bundle(result, root, app_ctx.fs)


__all__ = [
    "check_hooks_in_dir",
    "load_and_compile_hooks",
    "parse_config_scope",
    "parse_harness_targets_csv",
]
