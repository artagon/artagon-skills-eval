"""APFS/NFC collision checks, confined CAS write, and read-only drift checks for templates."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Sequence
from pathlib import Path

from artagon_agent_gen.domain.config.drift import (
    DriftEntry,
    DriftKind,
    DriftReport,
    build_modified_drift_entry,
)
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.hooks.models import OperatorTrustContext
from artagon_agent_gen.domain.primitives import RawSha256Hex, SafeRelPath
from artagon_agent_gen.ports.filesystem import (
    ConfinedRoot,
    FilesystemPort,
    WriteEntry,
    WriteReport,
)
from artagon_agent_gen.shell.bootstrap import AppContext, open_confined_root
from artagon_agent_gen.shell.fs import assert_no_path_collisions
from artagon_agent_gen.shell.templates._common import TemplateArtifact, TemplateCompileResult
from artagon_agent_gen.shims.paths import collision_key


def check_template_collisions(artifacts: Sequence[TemplateArtifact]) -> None:
    """Reject APFS case-folded / NFC-normalized or duplicate output paths before writing."""
    seen: set[tuple[int, int, str]] = set()
    for art in artifacts:
        key = collision_key(0, 0, str(art.rel_path))
        if key in seen:
            raise DomainError(
                "APFS/NFC or duplicate plugin output artifact path collision detected",
                exit_code=ExitCode.PATH_SAFETY,
                reason_code=ReasonCode.PATH_COLLISION,
            )
        seen.add(key)


def write_template_artifacts(
    artifacts: Sequence[TemplateArtifact],
    root: ConfinedRoot,
    fs: FilesystemPort,
) -> WriteReport:
    """Atomically write compiled template artifacts via FilesystemPort CAS."""
    assert_no_path_collisions([(root.root_id, art.rel_path) for art in artifacts])
    written: list[SafeRelPath] = []
    unchanged: list[SafeRelPath] = []
    for art in artifacts:
        try:
            current = fs.read_regular_snapshot(root, art.rel_path)
            if current.exists and current.content == art.content and current.mode == art.mode:
                unchanged.append(art.rel_path)
                continue
            _ = fs.write_atomic_cas(
                root,
                WriteEntry(
                    rel_path=art.rel_path,
                    payload=art.content,
                    mode=art.mode,
                    expected_snapshot=current,
                ),
            )
            written.append(art.rel_path)
        except DomainError as exc:
            return WriteReport(
                written=tuple(written),
                unchanged=tuple(unchanged),
                failed_at=art.rel_path,
                error=exc,
            )
    return WriteReport(written=tuple(written), unchanged=tuple(unchanged))


def _classify_template_drift(
    art: TemplateArtifact,
    root: ConfinedRoot,
    fs: FilesystemPort,
) -> DriftEntry | None:
    try:
        snap = fs.read_regular_snapshot(root, art.rel_path)
    except DomainError as exc:
        if exc.reason_code is ReasonCode.SYMLINK_REJECTED:
            return DriftEntry(
                rel_path=art.rel_path,
                kind=DriftKind.SYMLINK_REJECTED,
                is_secret_bearing=art.is_secret_bearing,
                expected_sha256=art.sha256,
                expected_mode=art.mode,
            )
        raise
    if not snap.exists or snap.content is None:
        return DriftEntry(
            rel_path=art.rel_path,
            kind=DriftKind.MISSING,
            is_secret_bearing=art.is_secret_bearing,
            expected_sha256=art.sha256,
            expected_mode=art.mode,
        )
    actual_sha = snap.sha256 or RawSha256Hex(hashlib.sha256(snap.content).hexdigest())
    if snap.content == art.content:
        if snap.mode is None or snap.mode == art.mode:
            return None
        return DriftEntry(
            rel_path=art.rel_path,
            kind=DriftKind.MODE_CHANGED,
            is_secret_bearing=art.is_secret_bearing,
            expected_sha256=art.sha256,
            actual_sha256=actual_sha,
            expected_mode=art.mode,
            actual_mode=snap.mode,
        )
    try:
        expected_text = art.content.decode()
        existing_text = snap.content.decode()
    except UnicodeDecodeError:
        return DriftEntry(
            rel_path=art.rel_path,
            kind=DriftKind.MALFORMED_EXISTING,
            is_secret_bearing=art.is_secret_bearing,
            expected_sha256=art.sha256,
            actual_sha256=actual_sha,
            expected_mode=art.mode,
            actual_mode=snap.mode,
        )
    return build_modified_drift_entry(
        rel_path=art.rel_path,
        existing_text=existing_text,
        expected_text=expected_text,
        actual_sha256=actual_sha,
        expected_sha256=art.sha256,
        is_secret_bearing=art.is_secret_bearing,
    )


def check_template_artifacts(
    artifacts: Sequence[TemplateArtifact],
    root: ConfinedRoot,
    fs: FilesystemPort,
) -> DriftReport:
    """Strictly read-only drift verification for compiled template artifacts."""
    entries: list[DriftEntry] = []
    for art in artifacts:
        drift = _classify_template_drift(art, root, fs)
        if drift is not None:
            entries.append(drift)
    ordered = tuple(sorted(entries, key=lambda item: (str(item.rel_path), item.kind.value)))
    return DriftReport(entries=ordered)


def check_template_artifacts_in_dir(
    artifacts: Sequence[TemplateArtifact],
    output_dir: Path,
    app_ctx: AppContext,
) -> DriftReport:
    """Strictly read-only drift verification against output_dir without creating directories."""
    if not output_dir.exists() and not output_dir.is_symlink():
        cur = Path(os.path.abspath(output_dir))
        while not cur.exists() and not cur.is_symlink():
            parent = cur.parent
            if parent == cur:
                break
            cur = parent
        with open_confined_root(app_ctx, cur, writable=False):
            pass
        missing = tuple(
            DriftEntry(
                rel_path=art.rel_path,
                kind=DriftKind.MISSING,
                is_secret_bearing=art.is_secret_bearing,
                expected_sha256=art.sha256,
                expected_mode=art.mode,
            )
            for art in artifacts
        )
        return DriftReport(entries=missing)
    with open_confined_root(app_ctx, output_dir, writable=False) as root:
        return check_template_artifacts(artifacts, root, app_ctx.fs)


def load_and_compile_plugin_bundle(
    spec: Path,
    *,
    family: str = "plugins",
    targets: str | None = None,
    command_targets: str | None,
    rule_targets: str | None,
    hook_targets: str | None,
    scope: str,
    app_ctx: AppContext,
    trust: OperatorTrustContext,
) -> TemplateCompileResult:
    """Load a confined PluginBundle and compile across parsed CLI targets and scope."""
    from artagon_agent_gen.shell.hooks._cli_helpers import (
        parse_config_scope,
        parse_harness_targets_csv,
    )
    from artagon_agent_gen.shell.loaders.hooks_templates import (
        load_command_bundle,
        load_plugin_bundle,
        load_rule_bundle,
    )
    from artagon_agent_gen.shell.templates.commands import compile_command_bundle
    from artagon_agent_gen.shell.templates.compiler import compile_plugin_bundle
    from artagon_agent_gen.shell.templates.rules import compile_rule_bundle

    typed_scope = parse_config_scope(scope)
    if family == "commands":
        return compile_command_bundle(
            load_command_bundle(spec, fs=app_ctx.fs),
            targets=parse_harness_targets_csv(targets or command_targets),
            scope=typed_scope,
        )
    if family == "rules":
        return compile_rule_bundle(
            load_rule_bundle(spec, fs=app_ctx.fs),
            targets=parse_harness_targets_csv(targets or rule_targets),
        )
    bundle = load_plugin_bundle(spec, fs=app_ctx.fs)
    return compile_plugin_bundle(
        bundle,
        command_targets=parse_harness_targets_csv(command_targets),
        rule_targets=parse_harness_targets_csv(rule_targets),
        hook_targets=parse_harness_targets_csv(hook_targets),
        scope=typed_scope,
        trust=trust,
    )


__all__ = [
    "check_template_artifacts",
    "check_template_artifacts_in_dir",
    "check_template_collisions",
    "load_and_compile_plugin_bundle",
    "write_template_artifacts",
]
