"""Dirfd-confined loader for rule-gen/v2 bundle.yaml, policy.yaml, and bodies/*.md."""

from __future__ import annotations

import os
import stat
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Final

from pydantic import ValidationError

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.templates.workspace_rules import (
    WorkspaceRuleBundle,
    WorkspaceRulePolicy,
)
from artagon_agent_gen.domain.validation_errors import validation_error_details
from artagon_agent_gen.shell._fs_ops import (
    DIR_OPEN_FLAGS,
    READ_OPEN_FLAGS,
    map_os_error,
    open_root_dirfd,
)
from artagon_agent_gen.shell.loaders._rules_yaml import (
    MAX_YAML_DEPTH,
    MAX_YAML_NODES,
    parse_strict_yaml_mapping,
)

MAX_RULE_YAML_BYTES: Final[int] = 200_000
MAX_RULE_BODY_BYTES: Final[int] = 64_000


def _verify_regular_fd(fd: int, root_dev: int, label: str) -> None:
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):
        raise DomainError(
            f"Refusing non-regular file: {label}",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.SPECIAL_FILE_REJECTED,
        )
    if st.st_dev != root_dev or st.st_nlink != 1:
        raise DomainError(
            f"Refusing cross-device or hardlinked file: {label}",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.HARDLINK_REJECTED,
        )


def _read_bounded_fd(fd: int, max_bytes: int, label: str) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while total <= max_bytes:
        chunk = os.read(fd, max_bytes - total + 1)
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    if total > max_bytes:
        raise DomainError(
            f"File exceeds {max_bytes} byte limit: {label}",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    return b"".join(chunks)


def _read_regular_text_from_dirfd(
    dir_fd: int,
    root_dev: int,
    filename: str,
    *,
    max_bytes: int,
    label: str,
) -> str:
    try:
        fd = os.open(filename, READ_OPEN_FLAGS, dir_fd=dir_fd)
    except OSError as exc:
        raise map_os_error(exc, label) from exc
    try:
        _verify_regular_fd(fd, root_dev, label)
        raw = _read_bounded_fd(fd, max_bytes, label)
    except OSError as exc:
        raise map_os_error(exc, label) from exc
    finally:
        os.close(fd)
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise DomainError(
            f"File is not valid UTF-8: {label}",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.SCHEMA_PARSE_ERROR,
        ) from exc


def _load_bodies_confined(
    bundle_dir_fd: int,
    bundle_dev: int,
    bundle: WorkspaceRuleBundle,
) -> Mapping[str, str]:
    try:
        bodies_fd = os.open("bodies", DIR_OPEN_FLAGS, dir_fd=bundle_dir_fd)
    except OSError as exc:
        raise map_os_error(exc, "bodies") from exc
    try:
        st = os.fstat(bodies_fd)
        if not stat.S_ISDIR(st.st_mode) or st.st_dev != bundle_dev:
            raise DomainError(
                "bodies directory failed confinement check",
                exit_code=ExitCode.PATH_SAFETY,
                reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
            )
        bodies: dict[str, str] = {}
        for rule in bundle.rules:
            rel_key = str(rule.body.path)
            if rel_key in bodies:
                continue
            leaf = rel_key.split("/", 1)[1]
            bodies[rel_key] = _read_regular_text_from_dirfd(
                bodies_fd,
                bundle_dev,
                leaf,
                max_bytes=MAX_RULE_BODY_BYTES,
                label=rel_key,
            )
    finally:
        os.close(bodies_fd)
    return MappingProxyType(bodies)


def load_workspace_rule_bundle(
    bundle_path: Path,
) -> tuple[WorkspaceRuleBundle, Mapping[str, str]]:
    """Load `bundle.yaml` and referenced `bodies/*.md` strictly via O_DIRECTORY|O_NOFOLLOW."""
    if not bundle_path.name or bundle_path.name in (".", ".."):
        raise DomainError(
            "Invalid bundle filename",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
        )
    parent_fd, _ = open_root_dirfd(bundle_path.parent)
    try:
        parent_st = os.fstat(parent_fd)
        raw_text = _read_regular_text_from_dirfd(
            parent_fd,
            parent_st.st_dev,
            bundle_path.name,
            max_bytes=MAX_RULE_YAML_BYTES,
            label=bundle_path.name,
        )
        mapping = parse_strict_yaml_mapping(raw_text, source_label=bundle_path.name)
        try:
            bundle = WorkspaceRuleBundle.model_validate(mapping)
        except ValidationError as exc:
            raise DomainError(
                f"Workspace rule bundle validation failed: {bundle_path.name}",
                exit_code=ExitCode.VALIDATION,
                reason_code=ReasonCode.SCHEMA_PARSE_ERROR,
                details=validation_error_details(exc, WorkspaceRuleBundle),
            ) from exc
        bodies = _load_bodies_confined(parent_fd, parent_st.st_dev, bundle)
        return bundle, bodies
    finally:
        os.close(parent_fd)


def load_workspace_rule_policy(policy_path: Path) -> WorkspaceRulePolicy:
    """Load independent `policy.yaml` strictly via O_DIRECTORY|O_NOFOLLOW."""
    if not policy_path.name or policy_path.name in (".", ".."):
        raise DomainError(
            "Invalid policy filename",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
        )
    parent_fd, _ = open_root_dirfd(policy_path.parent)
    try:
        parent_st = os.fstat(parent_fd)
        raw_text = _read_regular_text_from_dirfd(
            parent_fd,
            parent_st.st_dev,
            policy_path.name,
            max_bytes=MAX_RULE_YAML_BYTES,
            label=policy_path.name,
        )
        mapping = parse_strict_yaml_mapping(raw_text, source_label=policy_path.name)
        try:
            return WorkspaceRulePolicy.model_validate(mapping)
        except ValidationError as exc:
            raise DomainError(
                f"Workspace rule policy validation failed: {policy_path.name}",
                exit_code=ExitCode.VALIDATION,
                reason_code=ReasonCode.SCHEMA_PARSE_ERROR,
                details=validation_error_details(exc, WorkspaceRulePolicy),
            ) from exc
    finally:
        os.close(parent_fd)


__all__ = [
    "MAX_RULE_BODY_BYTES",
    "MAX_RULE_YAML_BYTES",
    "MAX_YAML_DEPTH",
    "MAX_YAML_NODES",
    "load_workspace_rule_bundle",
    "load_workspace_rule_policy",
    "parse_strict_yaml_mapping",
]
