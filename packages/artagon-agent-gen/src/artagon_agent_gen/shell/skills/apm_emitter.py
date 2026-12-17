"""Deterministic APM apm.yml, v4 apm.lock.yaml, and v1 apm.exports.json emitters."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence

from artagon_agent_gen.domain.collections import thaw_json_value
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.primitives import (
    FileMode,
    RawSha256Hex,
    SafeRelPath,
)
from artagon_agent_gen.domain.skills.apm import (
    ApmDependencies,
    ApmExportFileMode,
    ApmExportRecord,
    ApmExportRole,
    ApmExportsManifest,
    ApmLockDependency,
    ApmLockfile,
    ApmManifest,
    ApmPackageIdentity,
    ApmSemVer,
    FramedSha256,
    IsoUtcTimestamp,
)
from artagon_agent_gen.domain.skills.names import PortableSkillName
from artagon_agent_gen.shell.skills._common import (
    CompiledSkillArtifact,
    dump_skill_json,
    make_skill_text_artifact,
    safe_yaml_dump,
)
from artagon_agent_gen.shims.paths import collision_key


def compute_framed_file_sha256(payload: bytes) -> FramedSha256:
    """Compute a framed lowercase 'sha256:<64-hex>' digest for a single file payload."""
    return f"sha256:{hashlib.sha256(payload).hexdigest()}"


def compute_framed_tree_sha256(entries: Sequence[tuple[SafeRelPath, bytes]]) -> FramedSha256:
    """Compute a deterministic length-framed tree SHA-256 over sorted (path, bytes) pairs."""
    seen: set[tuple[int, int, str]] = set()
    for rel_path, _ in entries:
        key = collision_key(0, 0, str(rel_path))
        if key in seen:
            raise DomainError(
                "APFS/NFC or duplicate path collision while hashing APM skill tree",
                exit_code=ExitCode.PATH_SAFETY,
                reason_code=ReasonCode.PATH_COLLISION,
            )
        seen.add(key)
    hasher = hashlib.sha256()
    for rel_path, payload in sorted(entries, key=lambda item: str(item[0])):
        path_bytes = str(rel_path).encode("utf-8")
        hasher.update(f"file:{len(path_bytes)}:".encode("ascii"))
        hasher.update(path_bytes)
        hasher.update(f":{len(payload)}:".encode("ascii"))
        hasher.update(payload)
        hasher.update(b"\n")
    return f"sha256:{hasher.hexdigest()}"


def compute_export_record(
    rel_path: SafeRelPath,
    role: ApmExportRole,
    payload: bytes,
    *,
    mode: FileMode = 0o644,
) -> ApmExportRecord:
    """Derive a validated ApmExportRecord with raw and LF-normalized SHA-256 digests."""
    if mode not in (0o644, 0o755):
        raise DomainError(
            "APM export file mode must be 0644 or 0755",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    mode_str: ApmExportFileMode = "0755" if mode == 0o755 else "0644"
    try:
        _ = payload.decode("utf-8")
    except UnicodeDecodeError:
        normalized = payload
    else:
        normalized = payload.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    return ApmExportRecord(
        path=rel_path,
        role=role,
        sha256=RawSha256Hex(hashlib.sha256(payload).hexdigest()),
        normalized_sha256=RawSha256Hex(hashlib.sha256(normalized).hexdigest()),
        mode=mode_str,
    )


def _deps_to_wire(deps: ApmDependencies) -> dict[str, list[object]]:
    return {
        "apm": [entry if isinstance(entry, str) else thaw_json_value(entry) for entry in deps.apm],
        "mcp": [entry if isinstance(entry, str) else thaw_json_value(entry) for entry in deps.mcp],
        "lsp": [entry if isinstance(entry, str) else thaw_json_value(entry) for entry in deps.lsp],
    }


def render_apm_manifest(manifest: ApmManifest) -> str:
    """Serialize an ApmManifest to deterministic LF-only apm.yml YAML."""
    doc: dict[str, object] = {}
    optional_scalars: tuple[tuple[str, object | None], ...] = (
        ("$schema", manifest.schema_url),
        ("name", str(manifest.name)),
        ("version", manifest.version),
        ("description", manifest.description),
        ("author", manifest.author),
        ("license", manifest.license),
        ("targets", list(manifest.targets) if manifest.targets is not None else None),
        ("target", manifest.target if manifest.targets is None else None),
        ("type", manifest.type),
    )
    for key, val in optional_scalars:
        if val is not None:
            doc[key] = val
    doc["dependencies"] = _deps_to_wire(manifest.dependencies)
    if manifest.dev_dependencies is not None:
        doc["devDependencies"] = _deps_to_wire(manifest.dev_dependencies)
    if manifest.includes is not None:
        doc["includes"] = (
            manifest.includes if isinstance(manifest.includes, str) else list(manifest.includes)
        )
    if manifest.scripts:
        doc["scripts"] = {k: manifest.scripts[k] for k in sorted(manifest.scripts)}
    return safe_yaml_dump(doc, sort_keys=False)


def emit_apm_manifest(
    manifest: ApmManifest,
    *,
    rel_path: str = "apm.yml",
) -> CompiledSkillArtifact:
    """Emit a deterministic apm.yml CompiledSkillArtifact."""
    return make_skill_text_artifact(
        rel_path=rel_path,
        text=render_apm_manifest(manifest),
        target=HarnessId.AGENT_SKILLS,
        skill_name=str(manifest.name),
    )


def _lock_dependency_to_wire(dep: ApmLockDependency) -> dict[str, object]:
    out: dict[str, object] = {"name": dep.name, "source": dep.source}
    if dep.repo_url is not None:
        out["repo_url"] = dep.repo_url
    if dep.requested_ref is not None:
        out["requested_ref"] = dep.requested_ref
    if dep.resolved_ref is not None:
        out["resolved_ref"] = dep.resolved_ref
    if dep.resolved_commit is not None:
        out["resolved_commit"] = dep.resolved_commit
    out["content_hash"] = dep.content_hash
    if dep.deployed_file_hashes:
        out["deployed_file_hashes"] = {
            str(path): dep.deployed_file_hashes[path]
            for path in sorted(dep.deployed_file_hashes, key=str)
        }
    if dep.deployed_files:
        out["deployed_files"] = sorted(str(path) for path in dep.deployed_files)
    return out


def build_apm_lockfile_v4(
    *,
    package_name: str,
    apm_version: ApmSemVer,
    tree_entries: Sequence[tuple[SafeRelPath, bytes]],
    generated_at: IsoUtcTimestamp | None = None,
    extra_dependencies: Sequence[ApmLockDependency] = (),
) -> ApmLockfile:
    """Construct a deterministic v4 ApmLockfile pinning framed tree and file SHA-256 digests."""
    sorted_entries = sorted(tree_entries, key=lambda item: str(item[0]))
    tree_hash = compute_framed_tree_sha256(sorted_entries)
    file_hashes = {rel: compute_framed_file_sha256(raw) for rel, raw in sorted_entries}
    deployed_paths = tuple(rel for rel, _ in sorted_entries)
    local_dep = ApmLockDependency(
        name=package_name,
        source="local",
        content_hash=tree_hash,
        deployed_file_hashes=file_hashes,
        deployed_files=deployed_paths,
    )
    all_deps = tuple(sorted((local_dep, *extra_dependencies), key=lambda item: item.name))
    return ApmLockfile(
        lockfile_version="4",
        generated_at=generated_at,
        apm_version=apm_version,
        dependencies=all_deps,
        deployments=deployed_paths,
    )


def render_apm_lockfile(lockfile: ApmLockfile) -> str:
    """Serialize an ApmLockfile (v1/v2/v4) to deterministic LF-only apm.lock.yaml YAML."""
    doc: dict[str, object] = {"lockfile_version": lockfile.lockfile_version}
    if lockfile.generated_at is not None:
        doc["generated_at"] = lockfile.generated_at
    doc["apm_version"] = lockfile.apm_version
    doc["dependencies"] = [
        _lock_dependency_to_wire(dep)
        for dep in sorted(lockfile.dependencies, key=lambda item: item.name)
    ]
    doc["deployments"] = [
        str(item) if isinstance(item, str) else thaw_json_value(item)
        for item in lockfile.deployments
    ]
    return safe_yaml_dump(doc, sort_keys=False)


def emit_apm_lockfile(
    lockfile: ApmLockfile,
    *,
    package_name: str,
    rel_path: str = "apm.lock.yaml",
) -> CompiledSkillArtifact:
    """Emit a deterministic apm.lock.yaml CompiledSkillArtifact."""
    return make_skill_text_artifact(
        rel_path=rel_path,
        text=render_apm_lockfile(lockfile),
        target=HarnessId.AGENT_SKILLS,
        skill_name=package_name,
    )


def build_apm_exports_manifest(
    *,
    package_name: PortableSkillName,
    package_version: ApmSemVer,
    apm_version: ApmSemVer,
    targets: Sequence[str],
    includes: Sequence[str],
    skills: Sequence[PortableSkillName],
    package_files: Sequence[ApmExportRecord],
    provenance_files: Sequence[ApmExportRecord] = (),
    native_references: Sequence[ApmExportRecord] = (),
) -> ApmExportsManifest:
    """Build a format_version=1 ApmExportsManifest separating portable vs native records."""
    return ApmExportsManifest(
        format_version=1,
        package=ApmPackageIdentity(name=package_name, version=package_version),
        apm_version=apm_version,
        targets=tuple(targets),
        includes=tuple(includes),
        skills=tuple(sorted(skills, key=str)),
        package_files=tuple(sorted(package_files, key=lambda item: (str(item.path), item.role))),
        provenance_files=tuple(
            sorted(provenance_files, key=lambda item: (str(item.path), item.role))
        ),
        native_references=tuple(
            sorted(native_references, key=lambda item: (str(item.path), item.role))
        ),
    )


def render_apm_exports(exports: ApmExportsManifest) -> str:
    """Serialize an ApmExportsManifest to deterministic sorted LF-only apm.exports.json."""
    return dump_skill_json(exports.model_dump(mode="json", by_alias=True), sort_keys=True)


def emit_apm_exports(
    exports: ApmExportsManifest,
    *,
    rel_path: str = "apm.exports.json",
) -> CompiledSkillArtifact:
    """Emit a deterministic apm.exports.json CompiledSkillArtifact."""
    return make_skill_text_artifact(
        rel_path=rel_path,
        text=render_apm_exports(exports),
        target=HarnessId.AGENT_SKILLS,
        skill_name=str(exports.package.name),
    )


__all__ = [
    "build_apm_exports_manifest",
    "build_apm_lockfile_v4",
    "compute_export_record",
    "compute_framed_file_sha256",
    "compute_framed_tree_sha256",
    "emit_apm_exports",
    "emit_apm_lockfile",
    "emit_apm_manifest",
    "render_apm_exports",
    "render_apm_lockfile",
    "render_apm_manifest",
]
