"""Validate the `artagon/tool-pin/v1` SkillSpec pin and load it with zero import-time disk I/O."""

from __future__ import annotations

import hmac
import re
from importlib import resources
from pathlib import Path
from typing import Annotated, Final, Literal, Self

from expression import Error, Ok
from pydantic import Field, StringConstraints, ValidationError, model_validator

from artagon_eval_core.domain.errors import EvalResult, SchemaUsageError
from artagon_eval_core.domain.primitives import (
    NonEmptyStr,
    RelativeRepoPath,
    Sha256Hex,
    static_redacted_literal,
)
from artagon_eval_core.domain.types import FrozenModel, PersistentMap
from artagon_eval_core.ports.filesystem import FilesystemPort
from artagon_eval_skillspec._common import tamper, usage

PIN_PACKAGE: Final = "artagon_eval_skillspec"
PIN_RESOURCE: Final = "skillspec_pin.json"
MAX_PIN_BYTES: Final = 65_536

# A pin file can only narrow these sets. It can never widen the allowlist or drop a refusal.
READ_ONLY_SUBCOMMANDS: Final[frozenset[str]] = frozenset(
    ("doctor", "boundary assess", "boundary check", "index", "route")
)
HARD_REFUSED_SUBCOMMANDS: Final[frozenset[str]] = frozenset(
    ("install", "pull", "update", "hook", "router", "boundary guard", "visibility")
)

SemVer = Annotated[str, StringConstraints(pattern=r"^\d+\.\d+\.\d+$")]
PlatformKey = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+-[a-z0-9_]+$")]
VersionRegex = Annotated[str, StringConstraints(min_length=2, max_length=256, pattern=r"^\^")]


def _check_subcommands(allowed: tuple[str, ...], refused: tuple[str, ...]) -> None:
    allowed_set, refused_set = frozenset(allowed), frozenset(refused)
    if len(allowed_set) != len(allowed) or len(refused_set) != len(refused):
        msg = "Pin subcommand lists must not contain duplicates"
        raise ValueError(msg)
    if not allowed_set <= READ_ONLY_SUBCOMMANDS or allowed_set & refused_set:
        msg = "Pin allowlist may contain only known read-only subcommands"
        raise ValueError(msg)
    if not refused_set >= HARD_REFUSED_SUBCOMMANDS:
        msg = "Pin refusal list must keep every mutating subcommand"
        raise ValueError(msg)


def _check_version_regex(version: str, version_regex: str) -> None:
    try:
        matched = re.search(version_regex, f"skillspec {version}\n")
    except re.error as exc:
        msg = "Pin version_regex is not a valid regular expression"
        raise ValueError(msg) from exc
    if matched is None:
        msg = "Pin version_regex does not match the pinned version"
        raise ValueError(msg)


class ToolPinManifest(FrozenModel):
    """Canonical `artagon/tool-pin/v1` manifest for the pinned `skillspec` Rust CLI."""

    schema_id: Literal["artagon/tool-pin/v1"] = Field(alias="schema")
    tool: Literal["skillspec"]
    crate: Literal["skillspec"]
    version: SemVer
    license: NonEmptyStr
    install_method: NonEmptyStr
    forbid_piped_install_scripts: Literal[True]
    version_flag: Literal["--version"]
    version_regex: VersionRegex
    allowed_subcommands: tuple[NonEmptyStr, ...] = Field(min_length=1)
    refused_subcommands: tuple[NonEmptyStr, ...] = Field(min_length=1)
    artifacts: PersistentMap[PlatformKey, Sha256Hex]

    @model_validator(mode="after")
    def _validate_policy(self) -> Self:
        _check_subcommands(self.allowed_subcommands, self.refused_subcommands)
        _check_version_regex(self.version, self.version_regex)
        return self


def _invalid_pin() -> SchemaUsageError:
    return usage(
        "invalid_skillspec_pin",
        static_redacted_literal("SkillSpec pin manifest failed validation"),
    )


def _unreadable_pin() -> SchemaUsageError:
    return usage(
        "skillspec_pin_unreadable",
        static_redacted_literal("SkillSpec pin manifest is missing, unsafe, or unreadable"),
    )


def parse_pin_manifest(text: str) -> EvalResult[ToolPinManifest]:
    """Parse untrusted pin JSON under strict validation without echoing its content."""
    try:
        return Ok(ToolPinManifest.model_validate_json(text))
    except ValidationError:
        return Error(_invalid_pin())


def load_packaged_pin() -> EvalResult[ToolPinManifest]:
    """Read the package-local pin lazily through `importlib.resources`."""
    try:
        text = resources.files(PIN_PACKAGE).joinpath(PIN_RESOURCE).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return Error(_unreadable_pin())
    return parse_pin_manifest(text)


def load_repo_pin(
    fs: FilesystemPort, repo_root: Path, pin_config_rel: RelativeRepoPath
) -> EvalResult[ToolPinManifest]:
    """Read an explicit repo-relative pin through the confined no-follow filesystem port."""
    return (
        fs.resolve_contained(repo_root, pin_config_rel)
        .bind(lambda path: fs.read_regular_utf8(path, max_bytes=MAX_PIN_BYTES))
        .map_error(lambda _: _unreadable_pin())
        .bind(parse_pin_manifest)
    )


def enforce_no_pin_drift(
    trusted: ToolPinManifest, candidate: ToolPinManifest
) -> EvalResult[ToolPinManifest]:
    """Reject a repo pin that disagrees with the packaged trust anchor.

    The repo pin may add platforms. It may not change the version, the version regex,
    or the digest of a platform that the packaged pin already lists.
    """
    digest_drift = any(
        (found := candidate.artifacts.get(platform)) is None
        or not hmac.compare_digest(found.encode("utf-8"), digest.encode("utf-8"))
        for platform, digest in trusted.artifacts.items()
    )
    allowed_drift = not set(candidate.allowed_subcommands) <= set(trusted.allowed_subcommands)
    refused_drift = not set(candidate.refused_subcommands) >= set(trusted.refused_subcommands)
    if (
        digest_drift
        or allowed_drift
        or refused_drift
        or candidate.version != trusted.version
        or candidate.version_regex != trusted.version_regex
    ):
        return Error(
            tamper(
                "skillspec_pin_drift",
                static_redacted_literal("Repo SkillSpec pin disagrees with the packaged pin"),
            )
        )
    return Ok(candidate)


def resolve_pin(
    fs: FilesystemPort, repo_root: Path, pin_config_rel: RelativeRepoPath
) -> EvalResult[ToolPinManifest]:
    """Load the repo pin, then verify it against the packaged trust anchor."""
    return load_repo_pin(fs, repo_root, pin_config_rel).bind(
        lambda candidate: load_packaged_pin().bind(
            lambda trusted: enforce_no_pin_drift(trusted, candidate)
        )
    )
