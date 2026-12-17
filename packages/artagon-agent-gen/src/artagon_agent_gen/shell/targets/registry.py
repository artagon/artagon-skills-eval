"""Exhaustive unified 11-target AgentTargetId ArtifactEmitter registry (partitioned match)."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final, Literal, Protocol, assert_never

from artagon_agent_gen.domain.agents.spec import AgentBundle, AgentTemplate
from artagon_agent_gen.domain.harnesses.ids import AgentTargetId, HarnessId
from artagon_agent_gen.domain.hooks.models import OperatorTrustContext
from artagon_agent_gen.domain.primitives import KebabSlug, Sha256Hex
from artagon_agent_gen.ports.emitter import ArtifactEmitter
from artagon_agent_gen.ports.templates import TemplatePort
from artagon_agent_gen.shell.targets._shared import TargetCompileOutput
from artagon_agent_gen.shell.targets.antigravity import AntigravityEmitter
from artagon_agent_gen.shell.targets.antigravity_ide import AntigravityIdeEmitter
from artagon_agent_gen.shell.targets.cao import CaoEmitter
from artagon_agent_gen.shell.targets.claude import ClaudeEmitter
from artagon_agent_gen.shell.targets.codex import CodexEmitter
from artagon_agent_gen.shell.targets.copilot import CopilotEmitter
from artagon_agent_gen.shell.targets.cursor import CursorEmitter
from artagon_agent_gen.shell.targets.gemini import GeminiEmitter
from artagon_agent_gen.shell.targets.kimi import KimiEmitter
from artagon_agent_gen.shell.targets.ntm import NtmEmitter
from artagon_agent_gen.shell.targets.opencode import OpenCodeEmitter

type PrimaryAgentTarget = Literal[
    HarnessId.CLAUDE,
    HarnessId.CODEX,
    HarnessId.COPILOT,
    HarnessId.ANTIGRAVITY,
    HarnessId.KIMI,
]
type ExtendedOnlyAgentTarget = Literal[HarnessId.CURSOR, HarnessId.ANTIGRAVITY_IDE]
type ExtendedAgentTarget = Literal[
    HarnessId.OPENCODE,
    HarnessId.GEMINI,
    HarnessId.NTM,
    HarnessId.CAO,
    HarnessId.CURSOR,
    HarnessId.ANTIGRAVITY_IDE,
]
#: Compatibility alias: `AgentTargetId` now covers all 11 targets (cursor and antigravity_ide).
type AnyAgentTargetId = AgentTargetId
type AnyAgentEmitter = (
    ClaudeEmitter
    | CodexEmitter
    | CopilotEmitter
    | AntigravityEmitter
    | KimiEmitter
    | OpenCodeEmitter
    | GeminiEmitter
    | NtmEmitter
    | CaoEmitter
    | CursorEmitter
    | AntigravityIdeEmitter
)
type _CompileArgs = tuple[TemplatePort, OperatorTrustContext, KebabSlug | None, Sha256Hex | None]


class _CompilableAgentEmitter[MetaT](ArtifactEmitter[AgentTemplate, MetaT], Protocol):
    @property
    def target(self) -> HarnessId: ...

    def compile_agent(
        self,
        spec: AgentTemplate,
        meta: MetaT,
        *,
        templates: TemplatePort,
        trust: OperatorTrustContext,
        bundle_name: KebabSlug | None = None,
        bundle_sha256: Sha256Hex | None = None,
    ) -> TargetCompileOutput: ...


_CLAUDE_EMITTER: Final[ClaudeEmitter] = ClaudeEmitter()
_CODEX_EMITTER: Final[CodexEmitter] = CodexEmitter()
_COPILOT_EMITTER: Final[CopilotEmitter] = CopilotEmitter()
_ANTIGRAVITY_EMITTER: Final[AntigravityEmitter] = AntigravityEmitter()
_KIMI_EMITTER: Final[KimiEmitter] = KimiEmitter()
_OPENCODE_EMITTER: Final[OpenCodeEmitter] = OpenCodeEmitter()
_GEMINI_EMITTER: Final[GeminiEmitter] = GeminiEmitter()
_NTM_EMITTER: Final[NtmEmitter] = NtmEmitter()
_CAO_EMITTER: Final[CaoEmitter] = CaoEmitter()
_CURSOR_EMITTER: Final[CursorEmitter] = CursorEmitter()
_ANTIGRAVITY_IDE_EMITTER: Final[AntigravityIdeEmitter] = AntigravityIdeEmitter()

AGENT_EMITTER_REGISTRY: Final[Mapping[AgentTargetId, AnyAgentEmitter]] = MappingProxyType(
    {
        HarnessId.CLAUDE: _CLAUDE_EMITTER,
        HarnessId.CODEX: _CODEX_EMITTER,
        HarnessId.COPILOT: _COPILOT_EMITTER,
        HarnessId.ANTIGRAVITY: _ANTIGRAVITY_EMITTER,
        HarnessId.KIMI: _KIMI_EMITTER,
        HarnessId.OPENCODE: _OPENCODE_EMITTER,
        HarnessId.GEMINI: _GEMINI_EMITTER,
        HarnessId.NTM: _NTM_EMITTER,
        HarnessId.CAO: _CAO_EMITTER,
        HarnessId.CURSOR: _CURSOR_EMITTER,
        HarnessId.ANTIGRAVITY_IDE: _ANTIGRAVITY_IDE_EMITTER,
    }
)

#: IDE subset kept for callers that list the two targets promoted in WP2.
EXTENDED_AGENT_EMITTER_REGISTRY: Final[
    Mapping[ExtendedOnlyAgentTarget, CursorEmitter | AntigravityIdeEmitter]
] = MappingProxyType(
    {HarnessId.CURSOR: _CURSOR_EMITTER, HarnessId.ANTIGRAVITY_IDE: _ANTIGRAVITY_IDE_EMITTER}
)

#: Compatibility alias of the unified registry.
ALL_AGENT_EMITTER_REGISTRY: Final[Mapping[AgentTargetId, AnyAgentEmitter]] = AGENT_EMITTER_REGISTRY


def _get_primary_emitter(target: PrimaryAgentTarget) -> AnyAgentEmitter:
    match target:
        case HarnessId.CLAUDE:
            return _CLAUDE_EMITTER
        case HarnessId.CODEX:
            return _CODEX_EMITTER
        case HarnessId.COPILOT:
            return _COPILOT_EMITTER
        case HarnessId.ANTIGRAVITY:
            return _ANTIGRAVITY_EMITTER
        case HarnessId.KIMI:
            return _KIMI_EMITTER
    assert_never(target)


def _get_extended_emitter(target: ExtendedAgentTarget) -> AnyAgentEmitter:
    match target:
        case HarnessId.OPENCODE:
            return _OPENCODE_EMITTER
        case HarnessId.GEMINI:
            return _GEMINI_EMITTER
        case HarnessId.NTM:
            return _NTM_EMITTER
        case HarnessId.CAO:
            return _CAO_EMITTER
        case HarnessId.CURSOR:
            return _CURSOR_EMITTER
        case HarnessId.ANTIGRAVITY_IDE:
            return _ANTIGRAVITY_IDE_EMITTER
    assert_never(target)


def get_agent_emitter(target: AgentTargetId) -> AnyAgentEmitter:
    """Resolve the concrete ArtifactEmitter for any of the 11 active agent targets."""
    match target:
        case (
            HarnessId.CLAUDE
            | HarnessId.CODEX
            | HarnessId.COPILOT
            | HarnessId.ANTIGRAVITY
            | HarnessId.KIMI
        ):
            return _get_primary_emitter(target)
        case (
            HarnessId.OPENCODE
            | HarnessId.GEMINI
            | HarnessId.NTM
            | HarnessId.CAO
            | HarnessId.CURSOR
            | HarnessId.ANTIGRAVITY_IDE
        ):
            return _get_extended_emitter(target)
    assert_never(target)


def compile_agent_with[MetaT](
    emitter: _CompilableAgentEmitter[MetaT],
    spec: AgentTemplate,
    *,
    templates: TemplatePort,
    trust: OperatorTrustContext,
    bundle_name: KebabSlug | None = None,
    bundle_sha256: Sha256Hex | None = None,
) -> TargetCompileOutput:
    """Invoke a PEP 695 generic agent emitter on a single AgentTemplate."""
    meta = emitter.extract_meta(spec)
    return emitter.compile_agent(
        spec,
        meta,
        templates=templates,
        trust=trust,
        bundle_name=bundle_name,
        bundle_sha256=bundle_sha256,
    )


def _call_emitter[MetaT](
    emitter: _CompilableAgentEmitter[MetaT], spec: AgentTemplate, args: _CompileArgs
) -> TargetCompileOutput:
    tpl, tr, bn, sha = args
    return compile_agent_with(
        emitter, spec, templates=tpl, trust=tr, bundle_name=bn, bundle_sha256=sha
    )


def _compile_primary_target(
    spec: AgentTemplate, target: PrimaryAgentTarget, args: _CompileArgs
) -> TargetCompileOutput:
    match target:
        case HarnessId.CLAUDE:
            return _call_emitter(_CLAUDE_EMITTER, spec, args)
        case HarnessId.CODEX:
            return _call_emitter(_CODEX_EMITTER, spec, args)
        case HarnessId.COPILOT:
            return _call_emitter(_COPILOT_EMITTER, spec, args)
        case HarnessId.ANTIGRAVITY:
            return _call_emitter(_ANTIGRAVITY_EMITTER, spec, args)
        case HarnessId.KIMI:
            return _call_emitter(_KIMI_EMITTER, spec, args)
    assert_never(target)


def _compile_extended_target(
    spec: AgentTemplate, target: ExtendedAgentTarget, args: _CompileArgs
) -> TargetCompileOutput:
    match target:
        case HarnessId.OPENCODE:
            return _call_emitter(_OPENCODE_EMITTER, spec, args)
        case HarnessId.GEMINI:
            return _call_emitter(_GEMINI_EMITTER, spec, args)
        case HarnessId.NTM:
            return _call_emitter(_NTM_EMITTER, spec, args)
        case HarnessId.CAO:
            return _call_emitter(_CAO_EMITTER, spec, args)
        case HarnessId.CURSOR:
            return _call_emitter(_CURSOR_EMITTER, spec, args)
        case HarnessId.ANTIGRAVITY_IDE:
            return _call_emitter(_ANTIGRAVITY_IDE_EMITTER, spec, args)
    assert_never(target)


def compile_agent_for_target(
    spec: AgentTemplate,
    target: AgentTargetId,
    *,
    templates: TemplatePort,
    trust: OperatorTrustContext,
    bundle_name: KebabSlug | None = None,
    bundle_sha256: Sha256Hex | None = None,
) -> TargetCompileOutput:
    """Exhaustively dispatch a single AgentTemplate to its matching target emitter."""
    args: _CompileArgs = (templates, trust, bundle_name, bundle_sha256)
    match target:
        case (
            HarnessId.CLAUDE
            | HarnessId.CODEX
            | HarnessId.COPILOT
            | HarnessId.ANTIGRAVITY
            | HarnessId.KIMI
        ):
            return _compile_primary_target(spec, target, args)
        case (
            HarnessId.OPENCODE
            | HarnessId.GEMINI
            | HarnessId.NTM
            | HarnessId.CAO
            | HarnessId.CURSOR
            | HarnessId.ANTIGRAVITY_IDE
        ):
            return _compile_extended_target(spec, target, args)
    assert_never(target)


def compile_bundle_extras_for_target(
    target: AgentTargetId,
    bundle: AgentBundle,
    *,
    templates: TemplatePort,
    trust: OperatorTrustContext,
) -> TargetCompileOutput:
    """Invoke bundle-level extra compilation for any of the 11 active agent targets."""
    return get_agent_emitter(target).compile_bundle_extras(bundle, templates=templates, trust=trust)


__all__ = [
    "AGENT_EMITTER_REGISTRY",
    "ALL_AGENT_EMITTER_REGISTRY",
    "EXTENDED_AGENT_EMITTER_REGISTRY",
    "AnyAgentEmitter",
    "AnyAgentTargetId",
    "ExtendedAgentTarget",
    "ExtendedOnlyAgentTarget",
    "PrimaryAgentTarget",
    "compile_agent_for_target",
    "compile_agent_with",
    "compile_bundle_extras_for_target",
    "get_agent_emitter",
]
