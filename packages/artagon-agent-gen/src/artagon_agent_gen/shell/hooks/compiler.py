"""Deterministic HookBundle compiler, confined write/drift checks, and Draft 2020-12 schema."""

from __future__ import annotations

import contextlib
import hashlib
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final, Protocol, assert_never

from pydantic import TypeAdapter

from artagon_agent_gen.domain.config.drift import (
    DriftEntry,
    DriftKind,
    DriftReport,
    build_modified_drift_entry,
)
from artagon_agent_gen.domain.config.scope import ConfigScope, ProjectScope
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import ACTIVE_HOOK_TARGETS, HarnessId
from artagon_agent_gen.domain.hooks.models import HookBundle, HookRule, OperatorTrustContext
from artagon_agent_gen.domain.hooks.policy_routing import PolicyRouting
from artagon_agent_gen.domain.primitives import FileMode, RawSha256Hex, SafeRelPath, Sha256Hex
from artagon_agent_gen.ports.filesystem import (
    ConfinedRoot,
    FilesystemPort,
    WriteEntry,
    WriteReport,
)
from artagon_agent_gen.shell._fs_locks import root_write_lock
from artagon_agent_gen.shell.fs import DirFdFilesystemAdapter, assert_no_path_collisions
from artagon_agent_gen.shell.hooks.emitters import (
    CompiledHookArtifact,
    emit_hook_bundle_for_harness,
)
from artagon_agent_gen.shell.hooks.policy_ir import PolicyIrArtifact, compile_policy_ir
from artagon_agent_gen.shims.paths import collision_key

DRAFT_2020_12_URI: Final[str] = "https://json-schema.org/draft/2020-12/schema"


class HookSchemaScope(StrEnum):
    """Typed Draft 2020-12 JSON Schema scopes for hook models."""

    BUNDLE = "bundle"
    RULE = "rule"


class HookFile(Protocol):
    """Structural view shared by harness hook artifacts and the policy IR artifact."""

    @property
    def rel_path(self) -> SafeRelPath: ...
    @property
    def content(self) -> bytes: ...
    @property
    def mode(self) -> FileMode: ...
    @property
    def sha256(self) -> Sha256Hex: ...
    @property
    def is_secret_bearing(self) -> bool: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class HookCompileResult:
    """Immutable deterministic output envelope of a standalone HookBundle compilation."""

    artifacts: tuple[CompiledHookArtifact, ...] = ()
    warnings: tuple[str, ...] = ()
    policy_ir: PolicyIrArtifact | None = None

    @property
    def files(self) -> tuple[HookFile, ...]:
        """All files to write/check: harness artifacts plus the optional policy IR."""
        extra: tuple[HookFile, ...] = () if self.policy_ir is None else (self.policy_ir,)
        return (*self.artifacts, *extra)

    def to_summary_dict(self) -> dict[str, object]:
        summary: dict[str, object] = {
            "artifacts": [art.to_summary_dict() for art in self.artifacts],
            "warnings": list(self.warnings),
        }
        if self.policy_ir is not None:
            summary["policy_ir"] = self.policy_ir.to_summary_dict()
        return summary


def _check_hook_artifact_collisions(files: Sequence[HookFile]) -> None:
    seen: set[tuple[int, int, str]] = set()
    for art in files:
        key = collision_key(0, 0, str(art.rel_path))
        if key in seen:
            raise DomainError(
                "APFS/NFC or duplicate hook output artifact path collision detected",
                exit_code=ExitCode.PATH_SAFETY,
                reason_code=ReasonCode.PATH_COLLISION,
            )
        seen.add(key)


def compile_hook_bundle(
    bundle: HookBundle,
    *,
    targets: Iterable[HarnessId] | None = None,
    scope: ConfigScope | None = None,
    trust: OperatorTrustContext | None = None,
    bundle_sha256: Sha256Hex | None = None,
    routing: PolicyRouting | None = None,
) -> HookCompileResult:
    """Compile a HookBundle across target harnesses via unified project_hook_bundle gate."""
    selected: tuple[HarnessId, ...] = (
        tuple(ACTIVE_HOOK_TARGETS) if targets is None else tuple(dict.fromkeys(targets))
    )
    eff_scope: ConfigScope = ProjectScope(kind="project") if scope is None else scope
    eff_trust = OperatorTrustContext() if trust is None else trust
    artifacts: list[CompiledHookArtifact] = []
    warnings: list[str] = []
    for harness in selected:
        art = emit_hook_bundle_for_harness(
            bundle,
            harness=harness,
            scope=eff_scope,
            trust=eff_trust,
            bundle_sha256=bundle_sha256,
            routing=routing,
        )
        artifacts.append(art)
        for warn in art.warnings:
            tagged = f"{harness.value}: {warn}"
            if tagged not in warnings:
                warnings.append(tagged)
    ordered = tuple(sorted(artifacts, key=lambda item: str(item.rel_path)))
    policy_ir = compile_policy_ir(bundle) if routing is not None else None
    result = HookCompileResult(artifacts=ordered, warnings=tuple(warnings), policy_ir=policy_ir)
    _check_hook_artifact_collisions(result.files)
    return result


def write_hook_bundle(
    result: HookCompileResult,
    root: ConfinedRoot,
    fs: FilesystemPort,
) -> WriteReport:
    """Atomically write compiled hook artifacts under shared root lock with no-clobber CAS."""
    assert_no_path_collisions([(root.root_id, art.rel_path) for art in result.files])
    lock_cm = (
        root_write_lock(root.root_id)
        if isinstance(fs, DirFdFilesystemAdapter)
        else contextlib.nullcontext()
    )
    written: list[SafeRelPath] = []
    unchanged: list[SafeRelPath] = []
    try:
        with lock_cm:
            for art in result.files:
                try:
                    current = fs.read_regular_snapshot(root, art.rel_path)
                    if (
                        current.exists
                        and current.content == art.content
                        and current.mode == art.mode
                    ):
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
    except DomainError as exc:
        first_rel = result.files[0].rel_path if result.files else None
        return WriteReport(
            written=tuple(written), unchanged=tuple(unchanged), failed_at=first_rel, error=exc
        )
    return WriteReport(written=tuple(written), unchanged=tuple(unchanged))


def _drift_entry(
    art: HookFile,
    kind: DriftKind,
    *,
    actual_sha256: Sha256Hex | None = None,
    actual_mode: FileMode | None = None,
) -> DriftEntry:
    return DriftEntry(
        rel_path=art.rel_path,
        kind=kind,
        is_secret_bearing=art.is_secret_bearing,
        expected_sha256=art.sha256,
        actual_sha256=actual_sha256,
        expected_mode=art.mode,
        actual_mode=actual_mode,
        diff=None,
    )


def _classify_hook_drift(
    art: HookFile,
    root: ConfinedRoot,
    fs: FilesystemPort,
) -> DriftEntry | None:
    try:
        snap = fs.read_regular_snapshot(root, art.rel_path)
    except DomainError as exc:
        if exc.reason_code is ReasonCode.SYMLINK_REJECTED:
            return _drift_entry(art, DriftKind.SYMLINK_REJECTED)
        raise
    if not snap.exists or snap.content is None:
        return _drift_entry(art, DriftKind.MISSING)
    actual_sha = snap.sha256 or RawSha256Hex(hashlib.sha256(snap.content).hexdigest())
    try:
        existing_text = snap.content.decode("utf-8")
    except UnicodeDecodeError:
        return _drift_entry(
            art,
            DriftKind.MALFORMED_EXISTING,
            actual_sha256=actual_sha,
            actual_mode=snap.mode,
        )
    if snap.content != art.content:
        return build_modified_drift_entry(
            rel_path=art.rel_path,
            existing_text=existing_text,
            expected_text=art.content.decode("utf-8"),
            actual_sha256=actual_sha,
            expected_sha256=art.sha256,
            is_secret_bearing=art.is_secret_bearing,
        )
    if snap.mode is not None and snap.mode != art.mode:
        return _drift_entry(
            art, DriftKind.MODE_CHANGED, actual_sha256=actual_sha, actual_mode=snap.mode
        )
    return None


def check_hook_bundle(
    result: HookCompileResult,
    root: ConfinedRoot,
    fs: FilesystemPort,
) -> DriftReport:
    """Strictly read-only drift verification for compiled hook artifacts via FilesystemPort."""
    entries: list[DriftEntry] = []
    for art in result.files:
        drift = _classify_hook_drift(art, root, fs)
        if drift is not None:
            entries.append(drift)
    ordered = tuple(sorted(entries, key=lambda item: (str(item.rel_path), item.kind.value)))
    return DriftReport(entries=ordered)


def export_hook_schema(scope: HookSchemaScope = HookSchemaScope.BUNDLE) -> dict[str, object]:
    """Export deterministic Draft 2020-12 JSON Schema for HookBundle or HookRule."""
    match scope:
        case HookSchemaScope.BUNDLE:
            schema = TypeAdapter(HookBundle).json_schema(mode="validation", by_alias=True)
            title = "ArtagonHookBundleV2"
        case HookSchemaScope.RULE:
            schema = TypeAdapter(HookRule).json_schema(mode="validation", by_alias=True)
            title = "ArtagonHookRuleV2"
        case _:
            assert_never(scope)
    return {
        "$schema": DRAFT_2020_12_URI,
        "title": title,
        **schema,
    }


def render_hook_schema(scope: HookSchemaScope = HookSchemaScope.BUNDLE) -> str:
    """Serialize deterministic LF-only Draft 2020-12 JSON Schema text for hooks."""
    return json.dumps(export_hook_schema(scope), indent=2, sort_keys=True) + "\n"


__all__ = [
    "DRAFT_2020_12_URI",
    "HookCompileResult",
    "HookFile",
    "HookSchemaScope",
    "check_hook_bundle",
    "compile_hook_bundle",
    "export_hook_schema",
    "render_hook_schema",
    "write_hook_bundle",
]
