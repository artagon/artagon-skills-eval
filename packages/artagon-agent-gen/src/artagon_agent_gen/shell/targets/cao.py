"""CAO (cli-agent-orchestrator v2.5.4) v2 ArtifactEmitter (`cao-profiles/<name>.md`)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from artagon_agent_gen.domain.agents.policies import ReadOnlyPolicy
from artagon_agent_gen.domain.agents.spec import AgentBundle, AgentTemplate
from artagon_agent_gen.domain.agents.targets.cao import (
    CAO_PROMPT_ONLY_PROVIDERS,
    CaoProfileConfig,
    validate_cao_stdio_mcp_trust,
)
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import AgentTargetId, HarnessId
from artagon_agent_gen.domain.hooks.models import OperatorTrustContext
from artagon_agent_gen.domain.primitives import KebabSlug, Sha256Hex
from artagon_agent_gen.ports.emitter import EmissionResult
from artagon_agent_gen.ports.templates import TemplatePort
from artagon_agent_gen.shell.targets._cao_render import (
    build_cao_frontmatter,
    derive_cao_allowed_tools,
)
from artagon_agent_gen.shell.targets._shared import (
    ProjectionWarning,
    TargetCompileOutput,
    dump_yaml_frontmatter,
    make_compiled_artifact,
    render_role_body,
    safe_yaml_dump,
)

MAX_CAO_FRONTMATTER_BYTES: Final[int] = 1_000_000

_COMPENSATING_READ_ONLY_PROSE: Final[str] = (
    "## Runtime Access Boundary\n\n"
    "Operate strictly read-only. Do not modify, create, delete, stage, commit, or push files, "
    "and do not run mutating shell commands or destructive MCP tools."
)


def _check_frontmatter_size(fm: Mapping[str, object]) -> None:
    dumped = safe_yaml_dump(dict(fm))
    if len(dumped.encode("utf-8")) > MAX_CAO_FRONTMATTER_BYTES:
        raise DomainError(
            "CAO profile frontmatter exceeds 1,000,000 byte limit",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )


def _collect_cao_warnings(
    spec: AgentTemplate,
    meta: CaoProfileConfig,
) -> tuple[ProjectionWarning, ...]:
    slug = str(spec.slug)
    warnings: list[ProjectionWarning] = []
    if meta.provider in CAO_PROMPT_ONLY_PROVIDERS:
        warnings.append(
            ProjectionWarning(
                target=HarnessId.CAO,
                agent=slug,
                code="cao_prompt_only_enforcement",
                severity="info",
                field_path="overrides.cao.provider",
                message=f"CAO provider {meta.provider!r} enforces tool bounds via prompt/sandbox rather than native tool allowlists.",
            )
        )
    if meta.native_agent is not None:
        warnings.append(
            ProjectionWarning(
                target=HarnessId.CAO,
                agent=slug,
                code="cao_native_agent_skips_overrides",
                severity="warning",
                field_path="overrides.cao.native_agent",
                message="CAO native_agent thin-wrapper skips model, claudeConfig, system_prompt, and mcpServers at launch.",
            )
        )
    return tuple(warnings)


def _assemble_cao_body(
    spec: AgentTemplate,
    meta: CaoProfileConfig,
    rendered_core: str,
) -> str:
    sections = [rendered_core.strip("\n")]
    if (
        meta.emit_compensating_prose
        and meta.provider in CAO_PROMPT_ONLY_PROVIDERS
        and isinstance(spec.policy, ReadOnlyPolicy)
    ):
        sections.append(_COMPENSATING_READ_ONLY_PROSE)
    if meta.transport_appendix is not None:
        sections.append(meta.transport_appendix.strip("\n"))
    return "\n\n".join(sections) + "\n"


class CaoEmitter:
    """ArtifactEmitter targeting CAO v2.5.4 Markdown profiles."""

    @property
    def target(self) -> AgentTargetId:
        return HarnessId.CAO

    @property
    def harness(self) -> str:
        return HarnessId.CAO.value

    @property
    def surface(self) -> str:
        return "agents"

    def extract_meta(self, spec: AgentTemplate) -> CaoProfileConfig:
        return spec.overrides.cao if spec.overrides.cao is not None else CaoProfileConfig()

    def compile_agent(
        self,
        spec: AgentTemplate,
        meta: CaoProfileConfig,
        *,
        templates: TemplatePort,
        trust: OperatorTrustContext,
        bundle_name: KebabSlug | None = None,
        bundle_sha256: Sha256Hex | None = None,
    ) -> TargetCompileOutput:
        _ = (bundle_name, bundle_sha256)
        validate_cao_stdio_mcp_trust(meta, trust=trust)
        slug = str(spec.slug)
        profile_name = meta.name_override or slug
        allowed_tools = derive_cao_allowed_tools(spec, meta)
        rendered_core = render_role_body(
            spec,
            HarnessId.CAO,
            tuple(allowed_tools),
            templates=templates,
        )
        full_body = _assemble_cao_body(spec, meta, rendered_core)
        fm = build_cao_frontmatter(spec, meta, profile_name, allowed_tools)
        _check_frontmatter_size(fm)

        rel_path = (
            str(meta.output_path)
            if meta.output_path is not None
            else f"cao-profiles/{profile_name}.md"
        )
        artifact = make_compiled_artifact(
            rel_path=rel_path,
            text=dump_yaml_frontmatter(fm, full_body),
            target=HarnessId.CAO,
            agent=slug,
        )
        return TargetCompileOutput(
            artifacts=(artifact,),
            warnings=_collect_cao_warnings(spec, meta),
        )

    def emit(
        self,
        spec: AgentTemplate,
        meta: CaoProfileConfig,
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
        _ = (bundle, templates, trust)
        return TargetCompileOutput()


__all__ = ["MAX_CAO_FRONTMATTER_BYTES", "CaoEmitter"]
