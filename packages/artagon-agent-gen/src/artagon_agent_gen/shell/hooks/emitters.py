"""Standalone per-harness hook file emitters routed strictly through project_hook_bundle."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, assert_never

from artagon_agent_gen.domain.config.scope import ConfigScope, ProjectScope
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.capabilities import JsonNamedGroupsHookCaps
from artagon_agent_gen.domain.harnesses.ids import HarnessId, HookTargetId
from artagon_agent_gen.domain.harnesses.profile import HarnessProfile
from artagon_agent_gen.domain.harnesses.registry import HARNESS_REGISTRY
from artagon_agent_gen.domain.hooks.models import HookBundle, OperatorTrustContext
from artagon_agent_gen.domain.hooks.policy_routing import PolicyRouting
from artagon_agent_gen.domain.hooks.projector import (
    ProjectedHookRule,
    ProjectedHooks,
    project_hook_bundle,
)
from artagon_agent_gen.domain.primitives import (
    FileMode,
    KebabSlug,
    RawSafeRelPath,
    RawSha256Hex,
    SafeRelPath,
    Sha256Hex,
)
from artagon_agent_gen.ports.emitter import GeneratedArtifact
from artagon_agent_gen.shell.hooks._wire import (
    build_claude_hooks_payload,
    build_codex_hooks_payload,
    build_copilot_hooks_payload,
    dump_pretty_json,
)
from artagon_agent_gen.shell.hooks._wire_ext import (
    build_antigravity_hooks_payload,
    build_grok_hooks_payload,
    render_kimi_hooks_toml,
)
from artagon_agent_gen.shims.paths import validate_safe_rel_path

HOOK_TARGET_REL_PATHS: Final[Mapping[HookTargetId, SafeRelPath]] = MappingProxyType(
    {
        HarnessId.CLAUDE: RawSafeRelPath("claude/hooks.json"),
        HarnessId.CODEX: RawSafeRelPath("codex/hooks.json"),
        HarnessId.COPILOT: RawSafeRelPath("com.github.copilot/hooks.json"),
        HarnessId.ANTIGRAVITY: RawSafeRelPath("hooks.json"),
        HarnessId.KIMI: RawSafeRelPath("kimi/hooks.toml"),
        HarnessId.GROK: RawSafeRelPath("grok/hooks.json"),
    }
)

_HOOK_TARGET_LOOKUP: Final[Mapping[HarnessId, HookTargetId]] = MappingProxyType(
    {
        HarnessId.CLAUDE: HarnessId.CLAUDE,
        HarnessId.CODEX: HarnessId.CODEX,
        HarnessId.COPILOT: HarnessId.COPILOT,
        HarnessId.ANTIGRAVITY: HarnessId.ANTIGRAVITY,
        HarnessId.KIMI: HarnessId.KIMI,
        HarnessId.GROK: HarnessId.GROK,
    }
)


@dataclass(frozen=True, slots=True, kw_only=True)
class CompiledHookArtifact:
    """Single compiled standalone hook file artifact paired with harness and digest metadata."""

    artifact: GeneratedArtifact
    sha256: Sha256Hex
    target: HookTargetId
    bundle_name: str
    warnings: tuple[str, ...] = ()

    @property
    def rel_path(self) -> SafeRelPath:
        return self.artifact.rel_path

    @property
    def content(self) -> bytes:
        return self.artifact.content

    @property
    def mode(self) -> FileMode:
        return self.artifact.mode

    @property
    def is_secret_bearing(self) -> bool:
        return self.artifact.is_secret_bearing

    def to_summary_dict(self) -> dict[str, object]:
        return {
            "rel_path": str(self.rel_path),
            "bytes": len(self.content),
            "mode": oct(self.mode),
            "sha256": str(self.sha256),
            "target": self.target.value,
            "bundle": self.bundle_name,
        }


def make_hook_artifact(
    *,
    rel_path: str,
    text: str,
    target: HookTargetId,
    bundle_name: str,
    warnings: tuple[str, ...] = (),
    mode: FileMode = 0o644,
) -> CompiledHookArtifact:
    """Build a LF-only UTF-8 CompiledHookArtifact with validated safe relative path."""
    if "\r" in text:
        raise DomainError(
            "Compiled hook artifact contains forbidden CR/CRLF line endings",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    try:
        clean_path = RawSafeRelPath(validate_safe_rel_path(rel_path))
    except ValueError as exc:
        raise DomainError(
            "Compiled hook artifact path is not a safe relative POSIX path",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
        ) from exc
    normalized = text if text.endswith("\n") else text + "\n"
    raw = normalized.encode("utf-8")
    digest = RawSha256Hex(hashlib.sha256(raw).hexdigest())
    return CompiledHookArtifact(
        artifact=GeneratedArtifact(
            rel_path=clean_path,
            content=raw,
            mode=mode,
            is_secret_bearing=False,
        ),
        sha256=digest,
        target=target,
        bundle_name=bundle_name,
        warnings=warnings,
    )


def _render_projected_text(
    target: HookTargetId,
    profile: HarnessProfile,
    *,
    named_groups: Sequence[tuple[str, Sequence[ProjectedHookRule]]],
    description: str | None,
) -> str:
    flat_rules = tuple(rule for _, rules in named_groups for rule in rules)
    match target:
        case HarnessId.CLAUDE:
            return dump_pretty_json(build_claude_hooks_payload(flat_rules, description=description))
        case HarnessId.CODEX:
            return dump_pretty_json(build_codex_hooks_payload(flat_rules))
        case HarnessId.COPILOT:
            return dump_pretty_json(build_copilot_hooks_payload(flat_rules))
        case HarnessId.ANTIGRAVITY:
            if not isinstance(profile.hooks, JsonNamedGroupsHookCaps):
                raise DomainError(
                    "Antigravity profile missing JsonNamedGroupsHookCaps",
                    exit_code=ExitCode.INTERNAL_ERROR,
                    reason_code=ReasonCode.INTERNAL_ERROR,
                )
            return dump_pretty_json(build_antigravity_hooks_payload(named_groups, profile.hooks))
        case HarnessId.KIMI:
            return render_kimi_hooks_toml(flat_rules)
        case HarnessId.GROK:
            return dump_pretty_json(build_grok_hooks_payload(flat_rules, description=description))
    assert_never(target)


def _resolve_hook_target(harness_id: HarnessId) -> HookTargetId:
    target = _HOOK_TARGET_LOOKUP.get(harness_id)
    if target is None:
        raise DomainError(
            "Target harness is not an active standalone hook emitter target",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )
    return target


def emit_hook_bundles_for_harness(
    bundles: Sequence[HookBundle],
    *,
    harness: HarnessId,
    scope: ConfigScope | None = None,
    trust: OperatorTrustContext | None = None,
    bundle_digests: Mapping[KebabSlug, Sha256Hex] | None = None,
    routing: PolicyRouting | None = None,
) -> CompiledHookArtifact:
    """Project one or more HookBundles strictly through project_hook_bundle and emit target file."""
    if not bundles:
        raise DomainError(
            "At least one HookBundle is required to emit standalone hooks",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    profile = HARNESS_REGISTRY[harness]
    eff_scope: ConfigScope = ProjectScope(kind="project") if scope is None else scope
    eff_trust = OperatorTrustContext() if trust is None else trust
    named_groups: list[tuple[str, tuple[ProjectedHookRule, ...]]] = []
    warnings: list[str] = []
    for bundle in bundles:
        digest = None if bundle_digests is None else bundle_digests.get(bundle.name)
        projected: ProjectedHooks = project_hook_bundle(
            bundle,
            bundle_sha256=digest,
            profile=profile,
            scope=eff_scope,
            trust=eff_trust,
            routing=routing,
        )
        named_groups.append((str(bundle.name), projected.rules))
        for warn in projected.warnings:
            if warn not in warnings:
                warnings.append(warn)
    target = _resolve_hook_target(harness)
    first = bundles[0]
    rendered = _render_projected_text(
        target,
        profile,
        named_groups=named_groups,
        description=first.description if len(bundles) == 1 else None,
    )
    return make_hook_artifact(
        rel_path=str(HOOK_TARGET_REL_PATHS[target]),
        text=rendered,
        target=target,
        bundle_name=str(first.name),
        warnings=tuple(warnings),
    )


def emit_hook_bundle_for_harness(
    bundle: HookBundle,
    *,
    harness: HarnessId,
    scope: ConfigScope | None = None,
    trust: OperatorTrustContext | None = None,
    bundle_sha256: Sha256Hex | None = None,
    routing: PolicyRouting | None = None,
) -> CompiledHookArtifact:
    """Project a single HookBundle through project_hook_bundle and emit its standalone file."""
    digests: Mapping[KebabSlug, Sha256Hex] | None = (
        {bundle.name: bundle_sha256} if bundle_sha256 is not None else None
    )
    return emit_hook_bundles_for_harness(
        (bundle,),
        harness=harness,
        scope=scope,
        trust=trust,
        bundle_digests=digests,
        routing=routing,
    )


__all__ = [
    "HOOK_TARGET_REL_PATHS",
    "CompiledHookArtifact",
    "emit_hook_bundle_for_harness",
    "emit_hook_bundles_for_harness",
    "make_hook_artifact",
]
