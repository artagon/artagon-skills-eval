"""Shared deterministic YAML/JSON/secret formatting helpers and emitter DTOs for v2 targets."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Literal, Protocol, assert_never, cast

import yaml

from artagon_agent_gen.domain.agents.spec import AgentBundle, AgentTemplate
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import AgentTargetId
from artagon_agent_gen.domain.hooks.models import OperatorTrustContext
from artagon_agent_gen.domain.primitives import (
    FileMode,
    KebabSlug,
    RawSafeRelPath,
    RawSha256Hex,
    SafeRelPath,
    Sha256Hex,
)
from artagon_agent_gen.domain.security.secrets import (
    EnvRefValue,
    LiteralSecretValue,
    McpSecretOrRef,
)
from artagon_agent_gen.ports.emitter import ArtifactEmitter, EmissionResult, GeneratedArtifact
from artagon_agent_gen.ports.templates import TemplatePort
from artagon_agent_gen.shell.targets._body import (
    RichTemplateRenderer,
    extract_mcp_servers,
    format_mcp_tool,
    format_skill_ref,
    render_role_body,
)
from artagon_agent_gen.shims.paths import validate_safe_rel_path

type DiagnosticCode = Literal[
    "agy_plugin_tools_stripped",
    "claude_memory_enables_fs_writes",
    "codex_plugin_staged_standalone",
    "codex_sandbox_inheritance_drift",
    "copilot_body_exceeds_30k",
    "kimi_reuses_claude_artifact",
    "ntm_tools_not_enforced",
    "ntm_mcp_not_enforced",
    "ntm_part_truncated_warning",
    "cao_prompt_only_enforcement",
    "cao_native_agent_skips_overrides",
    "shell_not_os_sandboxed",
    "capability_unsupported_by_target",
    "escape_hatch_used",
]
type DiagnosticSeverity = Literal["info", "warning", "error"]


class _YamlSafeDumper(Protocol):
    def __call__(
        self,
        data: object,
        *,
        sort_keys: bool,
        allow_unicode: bool,
        width: int,
        default_flow_style: bool,
    ) -> str: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class ProjectionWarning:
    """Structured diagnostic emitted when a canonical v2 agent feature projects lossily."""

    target: AgentTargetId
    agent: str
    code: DiagnosticCode
    severity: DiagnosticSeverity
    field_path: str
    message: str
    remediation: str = ""

    def to_dict(self) -> dict[str, str]:
        return {
            "target": self.target.value,
            "agent": self.agent,
            "code": self.code,
            "severity": self.severity,
            "field_path": self.field_path,
            "message": self.message,
            "remediation": self.remediation,
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class CompiledArtifact:
    """Compiled artifact pairing a port GeneratedArtifact with target/agent/digest metadata."""

    artifact: GeneratedArtifact
    sha256: Sha256Hex
    target: AgentTargetId
    agent: str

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
            "agent": self.agent,
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class TargetCompileOutput:
    """Immutable per-target or bundle-extras compilation envelope."""

    artifacts: tuple[CompiledArtifact, ...] = ()
    warnings: tuple[ProjectionWarning, ...] = ()

    def to_emission_result(self) -> EmissionResult:
        return EmissionResult(
            artifacts=tuple(item.artifact for item in self.artifacts),
            warnings=tuple(warn.code for warn in self.warnings),
        )


class AgentTargetEmitter[MetaT](ArtifactEmitter[AgentTemplate, MetaT], Protocol):
    """Protocol implemented by all 9 active v2 agent target emitters."""

    @property
    def target(self) -> AgentTargetId: ...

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

    def compile_bundle_extras(
        self,
        bundle: AgentBundle,
        *,
        templates: TemplatePort,
        trust: OperatorTrustContext,
    ) -> TargetCompileOutput: ...


def safe_yaml_dump(data: object, *, sort_keys: bool = False) -> str:
    """Emit deterministic block-style LF-only YAML."""
    dumper = cast("_YamlSafeDumper", yaml.safe_dump)
    return dumper(
        data,
        sort_keys=sort_keys,
        allow_unicode=True,
        width=10_000,
        default_flow_style=False,
    )


def dump_yaml_frontmatter(frontmatter: Mapping[str, object], body: str) -> str:
    """Render deterministic YAML frontmatter + LF-only Markdown body."""
    dumped = safe_yaml_dump(dict(frontmatter), sort_keys=False)
    clean_body = body.strip("\n")
    return f"---\n{dumped}---\n\n{clean_body}\n"


def dump_json_text(data: object, *, sort_keys: bool = True) -> str:
    """Render deterministic LF-only pretty JSON."""
    return json.dumps(data, indent=2, sort_keys=sort_keys, ensure_ascii=False) + "\n"


def dedupe_preserve_order(items: Iterable[str]) -> list[str]:
    """Deduplicate strings preserving first-seen order."""
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def format_secret_or_ref(value: McpSecretOrRef) -> str:
    """Render an EnvRefValue as `${VAR}` or unwrap a LiteralSecretValue."""
    match value:
        case EnvRefValue(env_var=env_var):
            return f"${{{env_var}}}"
        case LiteralSecretValue(value=secret):
            return secret.get_secret_value()
    assert_never(value)


def format_secret_map[K: str](mapping: Mapping[K, McpSecretOrRef]) -> dict[str, str]:
    """Format a secret/ref mapping into a canonically key-sorted string dict."""
    return {str(k): format_secret_or_ref(mapping[k]) for k in sorted(mapping, key=str)}


def make_compiled_artifact(
    *,
    rel_path: str,
    text: str,
    target: AgentTargetId,
    agent: str,
    mode: FileMode = 0o644,
    is_secret_bearing: bool = False,
) -> CompiledArtifact:
    """Build a CompiledArtifact enforcing safe relative paths and LF-only UTF-8 bytes."""
    if "\r" in text:
        raise DomainError(
            "Compiled artifact contains forbidden CR/CRLF line endings",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    try:
        clean_path = RawSafeRelPath(validate_safe_rel_path(rel_path))
    except ValueError as exc:
        raise DomainError(
            "Compiled artifact path is not a safe relative POSIX path",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
        ) from exc
    normalized = text if text.endswith("\n") else text + "\n"
    raw = normalized.encode("utf-8")
    digest = RawSha256Hex(hashlib.sha256(raw).hexdigest())
    return CompiledArtifact(
        artifact=GeneratedArtifact(
            rel_path=clean_path,
            content=raw,
            mode=mode,
            is_secret_bearing=is_secret_bearing,
        ),
        sha256=digest,
        target=target,
        agent=agent,
    )


__all__ = [
    "AgentTargetEmitter",
    "CompiledArtifact",
    "DiagnosticCode",
    "DiagnosticSeverity",
    "ProjectionWarning",
    "RichTemplateRenderer",
    "TargetCompileOutput",
    "dedupe_preserve_order",
    "dump_json_text",
    "dump_yaml_frontmatter",
    "extract_mcp_servers",
    "format_mcp_tool",
    "format_secret_map",
    "format_secret_or_ref",
    "format_skill_ref",
    "make_compiled_artifact",
    "render_role_body",
    "safe_yaml_dump",
]
