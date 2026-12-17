"""Discriminated AccessPolicy ADT, deny-first glob evaluation, and target deny derivation."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Annotated, Final, Literal, assert_never

from pydantic import Field, StrictBool, model_validator

from artagon_agent_gen.domain.agents.capabilities import (
    McpTool,
    NativeToolEscapeHatch,
    ShellExec,
    ToolCapability,
    capability_access,
    is_mutating_capability,
    merge_opencode_subagent_permissions,
    project_capabilities,
)
from artagon_agent_gen.domain.base import FrozenBase
from artagon_agent_gen.domain.collections import PersistentMap, pmap_from
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.primitives import RawSafeRelPath, SafeRelPath
from artagon_agent_gen.shims.glob import match_glob
from artagon_agent_gen.shims.paths import validate_safe_rel_path

DEFAULT_DENY_GLOBS: Final[tuple[SafeRelPath, ...]] = (
    RawSafeRelPath(".git/**"),
    RawSafeRelPath(".claude/**"),
    RawSafeRelPath(".codex/**"),
    RawSafeRelPath(".agents/**"),
    RawSafeRelPath(".ntm/**"),
)

type OpenCodePermissionValue = (
    Literal["allow", "ask", "deny"] | PersistentMap[str, Literal["allow"]]
)


class ReadOnlyPolicy(FrozenBase):
    """Strictly read-only posture forbidding all mutating capabilities (no kind default)."""

    kind: Literal["read_only"]
    allow_read_only_shell: StrictBool = True
    allow_scratch_reports: tuple[SafeRelPath, ...] = ()


class RestrictedWritePolicy(FrozenBase):
    """Deny-first scoped write posture allowing edits only inside writable_globs."""

    kind: Literal["restricted_write"]
    writable_globs: tuple[SafeRelPath, ...] = Field(min_length=1)
    deny_globs: tuple[SafeRelPath, ...] = DEFAULT_DENY_GLOBS
    allow_shell_write: StrictBool = False
    allow_destructive_mcp: StrictBool = False

    @model_validator(mode="after")
    def _ensure_no_exact_overlap(self) -> RestrictedWritePolicy:
        if set(self.writable_globs) & set(self.deny_globs):
            raise ValueError("RestrictedWritePolicy writable_globs must not overlap deny_globs")
        return self


class FullWritePolicy(FrozenBase):
    """General read-write posture retaining deny-first protection on deny_globs."""

    kind: Literal["full_write"]
    deny_globs: tuple[SafeRelPath, ...] = DEFAULT_DENY_GLOBS
    allow_shell_write: StrictBool = True
    allow_destructive_mcp: StrictBool = False


type AccessPolicy = Annotated[
    ReadOnlyPolicy | RestrictedWritePolicy | FullWritePolicy,
    Field(discriminator="kind"),
]


def _matches_any(rel_path: str, patterns: tuple[SafeRelPath, ...]) -> bool:
    return any(match_glob(rel_path, str(pat)) for pat in patterns)


def is_path_writable(policy: AccessPolicy, rel_path: str) -> bool:
    """Evaluate deny-first path writability identically on Python 3.12 and 3.13+."""
    try:
        clean = validate_safe_rel_path(rel_path)
    except ValueError:
        return False
    match policy:
        case ReadOnlyPolicy():
            if _matches_any(clean, DEFAULT_DENY_GLOBS):
                return False
            return _matches_any(clean, policy.allow_scratch_reports)
        case RestrictedWritePolicy():
            if _matches_any(clean, policy.deny_globs):
                return False
            return _matches_any(clean, policy.writable_globs)
        case FullWritePolicy():
            return not _matches_any(clean, policy.deny_globs)
    assert_never(policy)


def _check_read_only_capability(cap: ToolCapability, policy: ReadOnlyPolicy) -> None:
    if is_mutating_capability(cap):
        raise ValueError("ReadOnlyPolicy forbids mutating capabilities")
    if not policy.allow_read_only_shell and capability_access(cap) == "exec":
        raise ValueError("ReadOnlyPolicy(allow_read_only_shell=False) forbids shell execution")


def _check_writable_policy_capability(
    cap: ToolCapability,
    *,
    allow_shell_write: bool,
    allow_destructive_mcp: bool,
) -> None:
    if isinstance(cap, ShellExec) and cap.mode == "read_write" and not allow_shell_write:
        raise ValueError("AccessPolicy(allow_shell_write=False) forbids read_write shell_exec")
    if isinstance(cap, McpTool) and cap.access == "write" and not allow_destructive_mcp:
        raise ValueError("AccessPolicy(allow_destructive_mcp=False) forbids write mcp_tool")
    if isinstance(cap, NativeToolEscapeHatch) and cap.access == "write" and not allow_shell_write:
        raise ValueError("AccessPolicy(allow_shell_write=False) forbids write native_tool")


def _validate_single_capability(cap: ToolCapability, policy: AccessPolicy) -> None:
    match policy:
        case ReadOnlyPolicy():
            _check_read_only_capability(cap, policy)
            return
        case RestrictedWritePolicy() | FullWritePolicy():
            _check_writable_policy_capability(
                cap,
                allow_shell_write=policy.allow_shell_write,
                allow_destructive_mcp=policy.allow_destructive_mcp,
            )
            return
    assert_never(policy)


def validate_capabilities_against_policy(
    capabilities: Iterable[ToolCapability],
    policy: AccessPolicy,
) -> None:
    """Validate that every capability satisfies the declared AccessPolicy."""
    for cap in capabilities:
        _validate_single_capability(cap, policy)


def derive_claude_disallowed_tools(policy: AccessPolicy) -> tuple[str, ...]:
    """Auto-derive Claude/Kimi disallowedTools from AccessPolicy."""
    match policy:
        case ReadOnlyPolicy():
            base = ["Write", "Edit", "NotebookEdit"]
            if not policy.allow_read_only_shell:
                base.append("Bash")
            return tuple(base)
        case RestrictedWritePolicy() | FullWritePolicy():
            return ()
    assert_never(policy)


def derive_codex_sandbox_mode(
    policy: AccessPolicy,
) -> Literal["read-only", "workspace-write"]:
    """Auto-derive Codex sandbox_mode from AccessPolicy."""
    match policy:
        case ReadOnlyPolicy():
            return "read-only"
        case RestrictedWritePolicy() | FullWritePolicy():
            return "workspace-write"
    assert_never(policy)


def derive_cao_permission_mode(
    policy: AccessPolicy,
) -> Literal["plan", "acceptEdits"]:
    """Auto-derive CAO permissionMode from AccessPolicy."""
    match policy:
        case ReadOnlyPolicy():
            return "plan"
        case RestrictedWritePolicy() | FullWritePolicy():
            return "acceptEdits"
    assert_never(policy)


def _apply_opencode_policy_rules(
    perms: dict[str, OpenCodePermissionValue],
    policy: AccessPolicy,
) -> dict[str, OpenCodePermissionValue]:
    match policy:
        case ReadOnlyPolicy():
            perms["edit"] = "deny"
            if not policy.allow_read_only_shell:
                perms["bash"] = "deny"
            return perms
        case RestrictedWritePolicy():
            _ = perms.setdefault("edit", "allow")
            if not policy.allow_shell_write and "bash" in perms:
                perms["bash"] = "ask"
            return perms
        case FullWritePolicy():
            _ = perms.setdefault("edit", "allow")
            return perms
    assert_never(policy)


def derive_opencode_permissions(
    capabilities: Iterable[ToolCapability],
    policy: AccessPolicy,
) -> PersistentMap[str, OpenCodePermissionValue]:
    """Auto-derive deterministic OpenCode permission map merging all SubagentSpawn entries."""
    cap_tuple = tuple(capabilities)
    allowed = sorted(set(project_capabilities(cap_tuple, HarnessId.OPENCODE)))
    perms: dict[str, OpenCodePermissionValue] = {tool_name: "allow" for tool_name in allowed}
    merged_task = merge_opencode_subagent_permissions(cap_tuple)
    if merged_task is not None:
        perms["task"] = merged_task
    finalized = _apply_opencode_policy_rules(perms, policy)
    return pmap_from(sorted(finalized.items(), key=lambda kv: kv[0]))


__all__ = [
    "DEFAULT_DENY_GLOBS",
    "AccessPolicy",
    "FullWritePolicy",
    "OpenCodePermissionValue",
    "ReadOnlyPolicy",
    "RestrictedWritePolicy",
    "derive_cao_permission_mode",
    "derive_claude_disallowed_tools",
    "derive_codex_sandbox_mode",
    "derive_opencode_permissions",
    "is_path_writable",
    "validate_capabilities_against_policy",
]
