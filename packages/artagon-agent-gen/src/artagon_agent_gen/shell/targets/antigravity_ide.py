"""Antigravity IDE v2 ArtifactEmitter delegating cleanly to the shared Antigravity format."""

from __future__ import annotations

from typing import Final, Literal

from artagon_agent_gen.domain.agents.spec import AgentBundle, AgentTemplate
from artagon_agent_gen.domain.agents.targets.antigravity import AntigravityTargetConfig
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.hooks.models import OperatorTrustContext
from artagon_agent_gen.domain.primitives import KebabSlug, Sha256Hex
from artagon_agent_gen.ports.emitter import EmissionResult
from artagon_agent_gen.ports.templates import TemplatePort
from artagon_agent_gen.shell.targets._shared import (
    CompiledArtifact,
    ProjectionWarning,
    TargetCompileOutput,
)
from artagon_agent_gen.shell.targets.antigravity import AntigravityEmitter

_DELEGATE: Final[AntigravityEmitter] = AntigravityEmitter()


class AntigravityIdeEmitter:
    """ArtifactEmitter for Antigravity IDE delegating to shared `agents/<slug>.md` format."""

    @property
    def target(self) -> Literal[HarnessId.ANTIGRAVITY_IDE]:
        return HarnessId.ANTIGRAVITY_IDE

    @property
    def harness(self) -> str:
        return HarnessId.ANTIGRAVITY_IDE.value

    @property
    def surface(self) -> str:
        return "agents"

    def extract_meta(self, spec: AgentTemplate) -> AntigravityTargetConfig:
        """Prefer `overrides.antigravity_ide`; fall back to the shared `overrides.antigravity`."""
        if spec.overrides.antigravity_ide is not None:
            return spec.overrides.antigravity_ide
        return _DELEGATE.extract_meta(spec)

    def compile_agent(
        self,
        spec: AgentTemplate,
        meta: AntigravityTargetConfig,
        *,
        templates: TemplatePort,
        trust: OperatorTrustContext,
        bundle_name: KebabSlug | None = None,
        bundle_sha256: Sha256Hex | None = None,
    ) -> TargetCompileOutput:
        base = _DELEGATE.compile_agent(
            spec,
            meta,
            templates=templates,
            trust=trust,
            bundle_name=bundle_name,
            bundle_sha256=bundle_sha256,
        )
        ide_target: Literal[HarnessId.ANTIGRAVITY_IDE] = HarnessId.ANTIGRAVITY_IDE
        artifacts = tuple(
            CompiledArtifact(
                artifact=item.artifact,
                sha256=item.sha256,
                target=ide_target,
                agent=item.agent,
            )
            for item in base.artifacts
        )
        warnings = tuple(
            ProjectionWarning(
                target=ide_target,
                agent=warn.agent,
                code=warn.code,
                severity=warn.severity,
                field_path=warn.field_path,
                message=warn.message,
                remediation=warn.remediation,
            )
            for warn in base.warnings
        )
        return TargetCompileOutput(artifacts=artifacts, warnings=warnings)

    def emit(
        self,
        spec: AgentTemplate,
        meta: AntigravityTargetConfig,
        *,
        templates: TemplatePort,
    ) -> EmissionResult:
        return self.compile_agent(
            spec,
            meta,
            templates=templates,
            trust=OperatorTrustContext(),
        ).to_emission_result()

    def compile_bundle_extras(
        self,
        bundle: AgentBundle,
        *,
        templates: TemplatePort,
        trust: OperatorTrustContext,
    ) -> TargetCompileOutput:
        return _DELEGATE.compile_bundle_extras(bundle, templates=templates, trust=trust)


__all__ = ["AntigravityIdeEmitter"]
