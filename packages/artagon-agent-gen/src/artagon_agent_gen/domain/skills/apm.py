"""APM manifest (apm.yml), versioned lockfile (apm.lock.yaml), and apm.exports.json ADTs."""

from __future__ import annotations

import datetime
import re
from typing import Annotated, Final, Literal

from pydantic import (
    AfterValidator,
    AliasChoices,
    BeforeValidator,
    Field,
    StrictStr,
    model_validator,
)

from artagon_agent_gen.domain.base import FrozenBase, FrozenModel, _reject_bool
from artagon_agent_gen.domain.collections import JsonValue, PersistentMap, pmap_empty
from artagon_agent_gen.domain.primitives import (
    LoopbackOrHttpsUrl,
    SafeRelPath,
    SafeText,
    Sha256Hex,
    SingleLineDescription,
)
from artagon_agent_gen.domain.skills.names import PortableSkillName
from artagon_agent_gen.domain.skills.scanner import find_forbidden_skill_path_components
from artagon_agent_gen.shims.paths import check_no_control_or_surrogate

APM_SEMVER_SCHEMA_PATTERN: Final[str] = r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$"
APM_SEMVER_RE: Final[re.Pattern[str]] = re.compile(
    r"\A\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?\Z"
)
GIT_COMMIT_SHA_SCHEMA_PATTERN: Final[str] = r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$"
GIT_COMMIT_SHA_RE: Final[re.Pattern[str]] = re.compile(r"\A[0-9a-f]{40}(?:[0-9a-f]{24})?\Z")
FRAMED_SHA256_SCHEMA_PATTERN: Final[str] = r"^sha256:[0-9a-f]{64}$"
FRAMED_SHA256_RE: Final[re.Pattern[str]] = re.compile(r"\Asha256:[0-9a-f]{64}\Z")


def _validate_semver(value: str) -> str:
    check_no_control_or_surrogate(value, allow_lf_tab=False)
    if APM_SEMVER_RE.fullmatch(value) is None:
        raise ValueError("Invalid APM semantic version string")
    return value


def _validate_git_commit_sha(value: str) -> str:
    check_no_control_or_surrogate(value, allow_lf_tab=False)
    if GIT_COMMIT_SHA_RE.fullmatch(value) is None:
        raise ValueError("Invalid lowercase hexadecimal Git commit SHA")
    return value


def _validate_framed_sha256(value: str) -> str:
    check_no_control_or_surrogate(value, allow_lf_tab=False)
    if FRAMED_SHA256_RE.fullmatch(value) is None:
        raise ValueError("Digest must use framed lowercase 'sha256:<64-hex>' format")
    return value


def _validate_iso_timestamp(value: str) -> str:
    check_no_control_or_surrogate(value, allow_lf_tab=False)
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValueError("Timestamp must be valid ISO-8601 format") from exc
    if parsed.tzinfo is None:
        raise ValueError("Timestamp must include an explicit timezone offset")
    return value


type ApmSemVer = Annotated[
    StrictStr,
    Field(min_length=5, max_length=128, pattern=APM_SEMVER_SCHEMA_PATTERN),
    AfterValidator(_validate_semver),
]

type GitCommitSha = Annotated[
    StrictStr,
    Field(min_length=40, max_length=64, pattern=GIT_COMMIT_SHA_SCHEMA_PATTERN),
    AfterValidator(_validate_git_commit_sha),
]

type FramedSha256 = Annotated[
    StrictStr,
    Field(min_length=71, max_length=71, pattern=FRAMED_SHA256_SCHEMA_PATTERN),
    AfterValidator(_validate_framed_sha256),
]

type IsoUtcTimestamp = Annotated[
    StrictStr,
    Field(min_length=20, max_length=64),
    AfterValidator(_validate_iso_timestamp),
]

type ApmPackageType = Literal[
    "skill",
    "instructions",
    "prompts",
    "agents",
    "hybrid",
    "package",
    "plugin",
]
type ApmLockfileVersion = Annotated[Literal["1", "2", "4"], BeforeValidator(_reject_bool)]
type ApmExportRole = Literal[
    "skill",
    "manifest",
    "lock",
    "adapter-map",
    "native-manifest",
    "marketplace",
    "host-runtime",
]
type ApmExportFileMode = Literal["0644", "0755"]
type ApmDependencyEntry = SafeText | PersistentMap[StrictStr, JsonValue]


def _empty_scripts_map() -> PersistentMap[StrictStr, SingleLineDescription]:
    return pmap_empty()


def _empty_deployed_hashes() -> PersistentMap[SafeRelPath, FramedSha256]:
    return pmap_empty()


class ApmDependencies(FrozenBase):
    """APM production or development dependency groups (`apm`, `mcp`, `lsp`)."""

    apm: tuple[ApmDependencyEntry, ...] = ()
    mcp: tuple[ApmDependencyEntry, ...] = ()
    lsp: tuple[ApmDependencyEntry, ...] = ()


class ApmManifest(FrozenBase):
    """APM package manifest (`apm.yml` manifest-v0.1.48) with targets/target exclusion."""

    schema_url: LoopbackOrHttpsUrl | None = Field(
        default=None,
        validation_alias=AliasChoices("$schema", "schema_url"),
        serialization_alias="$schema",
    )
    name: PortableSkillName
    version: ApmSemVer
    description: SingleLineDescription | None = None
    author: SingleLineDescription | None = None
    license: SingleLineDescription | None = None
    targets: tuple[SingleLineDescription, ...] | None = None
    target: SingleLineDescription | None = None
    type: ApmPackageType | None = None
    includes: Literal["auto"] | tuple[SafeText, ...] | None = None
    dependencies: ApmDependencies = Field(default_factory=ApmDependencies)
    dev_dependencies: ApmDependencies | None = Field(
        default=None,
        validation_alias=AliasChoices("devDependencies", "dev_dependencies"),
        serialization_alias="devDependencies",
    )
    scripts: PersistentMap[StrictStr, SingleLineDescription] = Field(
        default_factory=_empty_scripts_map
    )

    @model_validator(mode="after")
    def _validate_manifest_invariants(self) -> ApmManifest:
        if self.targets is not None and self.target is not None:
            raise ValueError("ApmManifest cannot specify both 'targets' and legacy 'target'")
        if self.targets is not None and len(set(self.targets)) != len(self.targets):
            raise ValueError("ApmManifest targets must not contain duplicates")
        if isinstance(self.includes, tuple):
            if any(not entry.strip() for entry in self.includes):
                raise ValueError("ApmManifest includes entries must not be empty")
            if len(set(self.includes)) != len(self.includes):
                raise ValueError("ApmManifest includes must not contain duplicate entries")
        return self


class ApmLockDependency(FrozenModel):
    """Pinned dependency resolution record inside apm.lock.yaml (zero trust approval fields)."""

    name: SingleLineDescription
    source: Literal["git", "registry", "local", "oci"] = "git"
    repo_url: LoopbackOrHttpsUrl | None = None
    requested_ref: SingleLineDescription | None = None
    resolved_ref: SingleLineDescription | None = None
    resolved_commit: GitCommitSha | None = None
    content_hash: FramedSha256
    deployed_file_hashes: PersistentMap[SafeRelPath, FramedSha256] = Field(
        default_factory=_empty_deployed_hashes
    )
    deployed_files: tuple[SafeRelPath, ...] = ()


class ApmLockfile(FrozenModel):
    """Versioned APM lockfile (`apm.lock.yaml` v1/v2/v4; zero trust approval fields)."""

    lockfile_version: ApmLockfileVersion = "1"
    generated_at: IsoUtcTimestamp | None = None
    apm_version: ApmSemVer
    dependencies: tuple[ApmLockDependency, ...] = ()
    deployments: tuple[SafeRelPath | PersistentMap[StrictStr, JsonValue], ...] = ()

    @model_validator(mode="after")
    def _validate_unique_dependencies(self) -> ApmLockfile:
        names = [dep.name for dep in self.dependencies]
        if len(names) != len(set(names)):
            raise ValueError("ApmLockfile dependencies must not contain duplicate names")
        return self


class ApmExportRecord(FrozenModel):
    """Single immutable source/native file integrity record inside apm.exports.json."""

    path: SafeRelPath
    role: ApmExportRole
    sha256: Sha256Hex
    normalized_sha256: Sha256Hex
    mode: ApmExportFileMode


class ApmPackageIdentity(FrozenModel):
    """Package identity block inside apm.exports.json."""

    name: PortableSkillName
    version: ApmSemVer


def _check_unique_export_records(records: tuple[ApmExportRecord, ...]) -> None:
    keys = [(str(rec.path), rec.role) for rec in records]
    if len(keys) != len(set(keys)):
        raise ValueError("ApmExportsManifest contains duplicate (path, role) export records")


class ApmExportsManifest(FrozenModel):
    """Strict apm.exports.json v1 integrity inventory matching generate-apm-exports.py."""

    format_version: Annotated[Literal[1], BeforeValidator(_reject_bool)] = 1
    package: ApmPackageIdentity
    apm_version: ApmSemVer
    targets: tuple[SingleLineDescription, ...] = Field(min_length=1)
    includes: tuple[SingleLineDescription, ...] = Field(min_length=1)
    skills: tuple[PortableSkillName, ...] = Field(min_length=1)
    package_files: tuple[ApmExportRecord, ...] = ()
    provenance_files: tuple[ApmExportRecord, ...] = ()
    native_references: tuple[ApmExportRecord, ...] = ()

    @model_validator(mode="after")
    def _validate_exports_integrity(self) -> ApmExportsManifest:
        if len(set(self.skills)) != len(self.skills):
            raise ValueError("ApmExportsManifest skills list must not contain duplicates")
        _check_unique_export_records(self.package_files)
        _check_unique_export_records(self.provenance_files)
        _check_unique_export_records(self.native_references)
        for rec in self.package_files:
            if rec.role == "skill" and find_forbidden_skill_path_components(str(rec.path)):
                raise ValueError("ApmExportsManifest skill file contains a forbidden path segment")
        return self


__all__ = [
    "APM_SEMVER_RE",
    "APM_SEMVER_SCHEMA_PATTERN",
    "FRAMED_SHA256_RE",
    "FRAMED_SHA256_SCHEMA_PATTERN",
    "GIT_COMMIT_SHA_RE",
    "GIT_COMMIT_SHA_SCHEMA_PATTERN",
    "ApmDependencies",
    "ApmDependencyEntry",
    "ApmExportFileMode",
    "ApmExportRecord",
    "ApmExportRole",
    "ApmExportsManifest",
    "ApmLockDependency",
    "ApmLockfile",
    "ApmLockfileVersion",
    "ApmManifest",
    "ApmPackageIdentity",
    "ApmPackageType",
    "ApmSemVer",
    "FramedSha256",
    "GitCommitSha",
    "IsoUtcTimestamp",
]
