"""Shared 5-domain SpecRef (`.py[:fn]` + YAML/JSON/TOML/MD) loader and FileRoleBody resolver."""

from __future__ import annotations

from pathlib import Path
from typing import cast

from pydantic import BaseModel

from artagon_agent_gen.domain.agents.spec import AgentBundle
from artagon_agent_gen.domain.hooks.models import HookBundle
from artagon_agent_gen.domain.hooks.trust import OperatorTrustContext
from artagon_agent_gen.domain.mcp.bundle import McpBundleSpec
from artagon_agent_gen.domain.result import AgentResult, Error, capture, ok
from artagon_agent_gen.domain.skills.template import SkillBundle
from artagon_agent_gen.domain.templates.bundle import PluginBundle
from artagon_agent_gen.ports.filesystem import FilesystemPort, ReadFilesystemPort
from artagon_agent_gen.shell.fs_result import ResultFilesystemAdapter
from artagon_agent_gen.shell.loaders._dsl_types import DslDomain
from artagon_agent_gen.shell.loaders._spec_ref_helpers import (
    LoadedSpec,
    SpecRef,
    load_dsl_spec,
    parse_spec_ref,
    resolve_agent_bundle_file_bodies,
    resolve_agents_under_project_root,
    sha256_confined_file,
)
from artagon_agent_gen.shell.loaders.agents import load_agent_bundle
from artagon_agent_gen.shell.loaders.hooks_templates import (
    load_hook_bundle_with_sha256,
    load_plugin_bundle_with_sha256,
)
from artagon_agent_gen.shell.loaders.mcp import load_mcp_bundle
from artagon_agent_gen.shell.loaders.skills import load_skill_bundle


def load_spec_ref_agents(
    raw_ref: str | Path,
    *,
    project_root: Path | None = None,
    trust: OperatorTrustContext | None = None,
    trust_python_dsl: bool = False,
    fs: FilesystemPort | None = None,
    read_fs: ReadFilesystemPort | None = None,
) -> AgentResult[LoadedSpec[AgentBundle]]:
    """Load an AgentBundle via shared SpecRef and resolve confined `kind: 'file'` bodies."""
    parsed = parse_spec_ref(raw_ref)
    if isinstance(parsed, Error):
        return Error(parsed.error)
    ref = parsed.ok
    eff_read_fs: ReadFilesystemPort = ResultFilesystemAdapter() if read_fs is None else read_fs
    eff_root = project_root if project_root is not None else ref.path.parent
    if ref.is_python_dsl:
        loaded_dsl = load_dsl_spec(
            ref,
            domain="agents",
            model_cls=AgentBundle,
            project_root=eff_root,
            trust=trust,
            trust_python_dsl=trust_python_dsl,
        )
        if isinstance(loaded_dsl, Error):
            return Error(loaded_dsl.error)
        mat = resolve_agents_under_project_root(loaded_dsl.ok.spec, eff_root, eff_read_fs)
        if isinstance(mat, Error):
            return Error(mat.error)
        return ok(LoadedSpec(spec=mat.ok, sha256=loaded_dsl.ok.sha256, ref=ref))
    digest_res = sha256_confined_file(ref.path, eff_read_fs)
    if isinstance(digest_res, Error):
        return Error(digest_res.error)
    bundle_res = capture(lambda: load_agent_bundle(ref.path, fs=fs))
    if isinstance(bundle_res, Error):
        return Error(bundle_res.error)
    mat = resolve_agents_under_project_root(bundle_res.ok, eff_root, eff_read_fs)
    if isinstance(mat, Error):
        return Error(mat.error)
    return ok(LoadedSpec(spec=mat.ok, sha256=digest_res.ok, ref=ref))


def load_spec_ref_mcp(
    raw_ref: str | Path,
    *,
    project_root: Path | None = None,
    trust: OperatorTrustContext | None = None,
    trust_python_dsl: bool = False,
    fs: FilesystemPort | None = None,
    read_fs: ReadFilesystemPort | None = None,
) -> AgentResult[LoadedSpec[McpBundleSpec]]:
    """Load an McpBundleSpec via shared SpecRef (YAML/JSON or `.py[:fn]`)."""
    parsed = parse_spec_ref(raw_ref)
    if isinstance(parsed, Error):
        return Error(parsed.error)
    ref = parsed.ok
    if ref.is_python_dsl:
        return load_dsl_spec(
            ref,
            domain="mcp",
            model_cls=McpBundleSpec,
            project_root=project_root,
            trust=trust,
            trust_python_dsl=trust_python_dsl,
        )
    eff_read_fs: ReadFilesystemPort = ResultFilesystemAdapter() if read_fs is None else read_fs
    digest_res = sha256_confined_file(ref.path, eff_read_fs)
    if isinstance(digest_res, Error):
        return Error(digest_res.error)
    spec_res = capture(lambda: load_mcp_bundle(ref.path, fs=fs))
    if isinstance(spec_res, Error):
        return Error(spec_res.error)
    return ok(LoadedSpec(spec=spec_res.ok, sha256=digest_res.ok, ref=ref))


def load_spec_ref_hooks(
    raw_ref: str | Path,
    *,
    project_root: Path | None = None,
    trust: OperatorTrustContext | None = None,
    trust_python_dsl: bool = False,
    fs: FilesystemPort | None = None,
) -> AgentResult[LoadedSpec[HookBundle]]:
    """Load a HookBundle via shared SpecRef (YAML/JSON or `.py[:fn]`)."""
    parsed = parse_spec_ref(raw_ref)
    if isinstance(parsed, Error):
        return Error(parsed.error)
    ref = parsed.ok
    if ref.is_python_dsl:
        return load_dsl_spec(
            ref,
            domain="hooks",
            model_cls=HookBundle,
            project_root=project_root,
            trust=trust,
            trust_python_dsl=trust_python_dsl,
        )
    loaded = capture(lambda: load_hook_bundle_with_sha256(ref.path, fs=fs))
    if isinstance(loaded, Error):
        return Error(loaded.error)
    bundle, digest = loaded.ok
    return ok(LoadedSpec(spec=bundle, sha256=digest, ref=ref))


def load_spec_ref_skills(
    raw_ref: str | Path,
    *,
    project_root: Path | None = None,
    trust: OperatorTrustContext | None = None,
    trust_python_dsl: bool = False,
    fs: FilesystemPort | None = None,
    read_fs: ReadFilesystemPort | None = None,
) -> AgentResult[LoadedSpec[SkillBundle]]:
    """Load a SkillBundle via shared SpecRef (YAML/JSON or `.py[:fn]`)."""
    parsed = parse_spec_ref(raw_ref)
    if isinstance(parsed, Error):
        return Error(parsed.error)
    ref = parsed.ok
    if ref.is_python_dsl:
        return load_dsl_spec(
            ref,
            domain="skills",
            model_cls=SkillBundle,
            project_root=project_root,
            trust=trust,
            trust_python_dsl=trust_python_dsl,
        )
    eff_read_fs: ReadFilesystemPort = ResultFilesystemAdapter() if read_fs is None else read_fs
    digest_res = sha256_confined_file(ref.path, eff_read_fs)
    if isinstance(digest_res, Error):
        return Error(digest_res.error)
    spec_res = capture(lambda: load_skill_bundle(ref.path, fs=fs))
    if isinstance(spec_res, Error):
        return Error(spec_res.error)
    return ok(LoadedSpec(spec=spec_res.ok, sha256=digest_res.ok, ref=ref))


def load_spec_ref_plugins(
    raw_ref: str | Path,
    *,
    project_root: Path | None = None,
    trust: OperatorTrustContext | None = None,
    trust_python_dsl: bool = False,
    fs: FilesystemPort | None = None,
) -> AgentResult[LoadedSpec[PluginBundle]]:
    """Load a PluginBundle via shared SpecRef (YAML/JSON or `.py[:fn]`)."""
    parsed = parse_spec_ref(raw_ref)
    if isinstance(parsed, Error):
        return Error(parsed.error)
    ref = parsed.ok
    if ref.is_python_dsl:
        return load_dsl_spec(
            ref,
            domain="plugins",
            model_cls=PluginBundle,
            project_root=project_root,
            trust=trust,
            trust_python_dsl=trust_python_dsl,
        )
    loaded = capture(lambda: load_plugin_bundle_with_sha256(ref.path, fs=fs))
    if isinstance(loaded, Error):
        return Error(loaded.error)
    bundle, digest = loaded.ok
    return ok(LoadedSpec(spec=bundle, sha256=digest, ref=ref))


def load_spec_ref(
    raw_ref: str | Path,
    *,
    domain: DslDomain,
    project_root: Path | None = None,
    trust: OperatorTrustContext | None = None,
    trust_python_dsl: bool = False,
    fs: FilesystemPort | None = None,
) -> AgentResult[LoadedSpec[BaseModel]]:
    """Unified 5-domain SpecRef dispatcher returning a validated LoadedSpec."""
    if domain == "agents":
        return cast(
            "AgentResult[LoadedSpec[BaseModel]]",
            load_spec_ref_agents(
                raw_ref,
                project_root=project_root,
                trust=trust,
                trust_python_dsl=trust_python_dsl,
                fs=fs,
            ),
        )
    if domain == "mcp":
        return cast(
            "AgentResult[LoadedSpec[BaseModel]]",
            load_spec_ref_mcp(
                raw_ref,
                project_root=project_root,
                trust=trust,
                trust_python_dsl=trust_python_dsl,
                fs=fs,
            ),
        )
    if domain == "hooks":
        return cast(
            "AgentResult[LoadedSpec[BaseModel]]",
            load_spec_ref_hooks(
                raw_ref,
                project_root=project_root,
                trust=trust,
                trust_python_dsl=trust_python_dsl,
                fs=fs,
            ),
        )
    if domain == "skills":
        return cast(
            "AgentResult[LoadedSpec[BaseModel]]",
            load_spec_ref_skills(
                raw_ref,
                project_root=project_root,
                trust=trust,
                trust_python_dsl=trust_python_dsl,
                fs=fs,
            ),
        )
    return cast(
        "AgentResult[LoadedSpec[BaseModel]]",
        load_spec_ref_plugins(
            raw_ref,
            project_root=project_root,
            trust=trust,
            trust_python_dsl=trust_python_dsl,
            fs=fs,
        ),
    )


__all__ = [
    "LoadedSpec",
    "SpecRef",
    "load_spec_ref",
    "load_spec_ref_agents",
    "load_spec_ref_hooks",
    "load_spec_ref_mcp",
    "load_spec_ref_plugins",
    "load_spec_ref_skills",
    "parse_spec_ref",
    "resolve_agent_bundle_file_bodies",
]
