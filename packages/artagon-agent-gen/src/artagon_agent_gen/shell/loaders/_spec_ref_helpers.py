"""Shared SpecRef data structures, confined SHA-256 reader, and FileRoleBody helpers."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel

from artagon_agent_gen.domain.agents.body import FileRoleBody
from artagon_agent_gen.domain.agents.spec import AgentBundle, AgentTemplate
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.hooks.trust import OperatorTrustContext
from artagon_agent_gen.domain.primitives import RawSafeRelPath, RawSha256Hex, Sha256Hex
from artagon_agent_gen.domain.result import AgentResult, Error, ok
from artagon_agent_gen.ports.filesystem import ReadFilesystemPort, ReadRoot
from artagon_agent_gen.shell.loaders._dsl_types import DslDomain
from artagon_agent_gen.shell.loaders.python_dsl import (
    load_python_dsl_for_domain,
    parse_python_spec_ref,
)
from artagon_agent_gen.shell.targets._body import resolve_file_role_body
from artagon_agent_gen.shims.paths import validate_safe_rel_path


@dataclass(frozen=True, slots=True, kw_only=True)
class SpecRef:
    """Parsed 5-domain specification reference (declarative path or `.py[:entrypoint]`)."""

    raw: str
    path: Path
    entrypoint: str | None = None
    is_python_dsl: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class LoadedSpec[ModelT: BaseModel]:
    """Validated specification paired with its source SHA-256 digest and parsed SpecRef."""

    spec: ModelT
    sha256: Sha256Hex
    ref: SpecRef


def parse_spec_ref(raw_ref: str | Path) -> AgentResult[SpecRef]:
    """Parse a path or `<path>.py[:<entrypoint>]` string into an immutable SpecRef."""
    raw = str(raw_ref)
    if "\x00" in raw:
        return Error(
            DomainError(
                "NUL byte in specification reference is forbidden",
                exit_code=ExitCode.PATH_SAFETY,
                reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
            )
        )
    try:
        path, entrypoint = parse_python_spec_ref(raw)
    except DomainError as exc:
        return Error(exc)
    is_py = path.suffix.lower() == ".py"
    return ok(SpecRef(raw=raw, path=path, entrypoint=entrypoint, is_python_dsl=is_py))


def has_dsl_trust(trust: OperatorTrustContext | None, trust_python_dsl: bool) -> bool:
    """Return True iff explicit Python DSL trust was granted via bool or OperatorTrustContext."""
    if trust_python_dsl is True:
        return True
    return trust is not None and trust.grant_for("dynamic_dsl") is not None


def sha256_confined_file(path: Path, fs: ReadFilesystemPort) -> AgentResult[Sha256Hex]:
    """Compute SHA-256 of a regular file via confined ReadRoot without following symlinks."""
    try:
        rel_name = RawSafeRelPath(validate_safe_rel_path(path.name))
    except ValueError:
        return Error(
            DomainError(
                "Invalid filename for specification file",
                exit_code=ExitCode.PATH_SAFETY,
                reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
            )
        )
    opened = fs.open_read_root(path.parent)
    if isinstance(opened, Error):
        return Error(opened.error)
    root = opened.ok
    try:
        snap_res = fs.read_snapshot(root, rel_name)
    finally:
        fs.close_root(root)
    if isinstance(snap_res, Error):
        return Error(snap_res.error)
    snap = snap_res.ok
    if not snap.exists or snap.content is None:
        return Error(
            DomainError(
                "Requested specification file does not exist",
                exit_code=ExitCode.IO_CONFIG,
                reason_code=ReasonCode.IO_CONFIG_ERROR,
            )
        )
    return ok(snap.sha256 or RawSha256Hex(hashlib.sha256(snap.content).hexdigest()))


def resolve_agent_bundle_file_bodies(
    bundle: AgentBundle,
    *,
    read_root: ReadRoot,
    fs: ReadFilesystemPort,
) -> AgentResult[AgentBundle]:
    """Materialize every `kind: 'file'` FileRoleBody inside an AgentBundle via ReadRoot."""
    if not any(isinstance(ag.body, FileRoleBody) for ag in bundle.agents):
        return ok(bundle)
    updated_agents: list[AgentTemplate] = []
    for ag in bundle.agents:
        if isinstance(ag.body, FileRoleBody):
            resolved = resolve_file_role_body(ag.body, read_root=read_root, fs=fs)
            if isinstance(resolved, Error):
                return Error(resolved.error)
            updated_agents.append(ag.evolve(body=resolved.ok))
        else:
            updated_agents.append(ag)
    return ok(bundle.evolve(agents=tuple(updated_agents)))


def resolve_agents_under_project_root(
    bundle: AgentBundle,
    root_dir: Path,
    read_fs: ReadFilesystemPort,
) -> AgentResult[AgentBundle]:
    """Open root_dir as a ReadRoot and materialize FileRoleBody instances when present."""
    if not any(isinstance(ag.body, FileRoleBody) for ag in bundle.agents):
        return ok(bundle)
    opened = read_fs.open_read_root(root_dir)
    if isinstance(opened, Error):
        return Error(opened.error)
    read_root = opened.ok
    try:
        return resolve_agent_bundle_file_bodies(bundle, read_root=read_root, fs=read_fs)
    finally:
        read_fs.close_root(read_root)


def load_dsl_spec[ModelT: BaseModel](
    ref: SpecRef,
    *,
    domain: DslDomain,
    model_cls: type[ModelT],
    project_root: Path | None,
    trust: OperatorTrustContext | None,
    trust_python_dsl: bool,
) -> AgentResult[LoadedSpec[ModelT]]:
    """Invoke the isolated Python DSL loader for one domain and wrap the result in LoadedSpec."""
    eff_root = project_root if project_root is not None else ref.path.parent
    dsl_res = load_python_dsl_for_domain(
        ref.raw,
        domain=domain,
        model_cls=model_cls,
        project_root=eff_root,
        trust_python_dsl=has_dsl_trust(trust, trust_python_dsl),
    )
    if isinstance(dsl_res, Error):
        return Error(dsl_res.error)
    model, digest = dsl_res.ok
    return ok(LoadedSpec(spec=model, sha256=digest, ref=ref))


__all__ = [
    "LoadedSpec",
    "SpecRef",
    "has_dsl_trust",
    "load_dsl_spec",
    "parse_spec_ref",
    "resolve_agent_bundle_file_bodies",
    "resolve_agents_under_project_root",
    "sha256_confined_file",
]
