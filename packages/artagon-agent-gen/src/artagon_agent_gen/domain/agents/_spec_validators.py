"""Pure cross-field policy and NTM validators for AgentTemplate."""

from __future__ import annotations

from typing import Final

from artagon_agent_gen.domain.agents.body import (
    MarkdownRoleBody,
    RoleBody,
    StructuredRoleBody,
    role_body_static_source_text,
)
from artagon_agent_gen.domain.agents.policies import ReadOnlyPolicy
from artagon_agent_gen.domain.agents.targets.antigravity import AntigravityTargetConfig
from artagon_agent_gen.domain.agents.targets.cao import CaoProfileConfig
from artagon_agent_gen.domain.agents.targets.claude import (
    ClaudeCliJsonConfig,
    ClaudeStandaloneConfig,
    ClaudeTargetConfig,
)
from artagon_agent_gen.domain.agents.targets.codex import (
    CodexDefaultPermissions,
    CodexSandboxPermission,
    CodexTargetConfig,
)
from artagon_agent_gen.domain.agents.targets.ntm import (
    NTM_MAX_PART_BYTES,
    NtmPersonaConfig,
    validate_ntm_body_text,
    validate_ntm_role_slug,
)

_WRITABLE_CODEX_SANDBOXES: Final[tuple[str, ...]] = ("workspace-write", "danger-full-access")
_WRITABLE_PERM_MODES: Final[tuple[str, ...]] = ("acceptEdits", "auto", "bypassPermissions")
_FORBIDDEN_CAO_RO_TOOLS: Final[tuple[str, ...]] = ("fs_write", "fs_*", "*")


def validate_ro_codex(codex: CodexTargetConfig, policy: ReadOnlyPolicy) -> None:
    """Reject writable Codex permission/shell overrides under ReadOnlyPolicy."""
    perms = codex.permissions
    if (
        isinstance(perms, CodexSandboxPermission)
        and perms.sandbox_mode in _WRITABLE_CODEX_SANDBOXES
    ):
        raise ValueError("ReadOnlyPolicy forbids writable codex sandbox_mode")
    if isinstance(perms, CodexDefaultPermissions) and perms.writable_roots:
        raise ValueError("ReadOnlyPolicy forbids codex default_permissions writable_roots")
    if (
        codex.features is not None
        and codex.features.shell_tool is True
        and not policy.allow_read_only_shell
    ):
        raise ValueError("ReadOnlyPolicy(allow_read_only_shell=False) forbids codex shell_tool")


def validate_ro_claude(claude: ClaudeTargetConfig) -> None:
    """Reject writable Claude permissionMode overrides under ReadOnlyPolicy."""
    if (
        isinstance(claude, (ClaudeStandaloneConfig, ClaudeCliJsonConfig))
        and claude.permission_mode in _WRITABLE_PERM_MODES
    ):
        raise ValueError("ReadOnlyPolicy forbids writable claude permissionMode")


def validate_ro_antigravity(agy: AntigravityTargetConfig, policy: ReadOnlyPolicy) -> None:
    """Reject eager or shell-enabling Antigravity overrides under ReadOnlyPolicy."""
    if agy.command_execution_policy == "eager":
        raise ValueError("ReadOnlyPolicy forbids antigravity commandExecutionPolicy='eager'")
    if not policy.allow_read_only_shell and agy.command_execution_policy not in (None, "off"):
        raise ValueError("ReadOnlyPolicy(allow_read_only_shell=False) forbids antigravity shell")


def validate_ro_cao(cao: CaoProfileConfig, policy: ReadOnlyPolicy) -> None:
    """Reject writable CAO permissionMode, codexConfig, or tool overrides under ReadOnlyPolicy."""
    if cao.permission_mode in _WRITABLE_PERM_MODES:
        raise ValueError("ReadOnlyPolicy forbids writable cao permissionMode")
    codex_sb = cao.codex_config.get("sandbox_mode")
    if isinstance(codex_sb, str) and codex_sb in _WRITABLE_CODEX_SANDBOXES:
        raise ValueError("ReadOnlyPolicy forbids writable cao codexConfig sandbox_mode")
    for token in cao.allowed_tools_extra:
        norm = token.strip().lower()
        if norm in _FORBIDDEN_CAO_RO_TOOLS or norm.startswith("fs_write"):
            raise ValueError("ReadOnlyPolicy forbids mutating cao allowed_tools_extra token")
        if not policy.allow_read_only_shell and norm == "execute_bash":
            raise ValueError("ReadOnlyPolicy(allow_read_only_shell=False) forbids execute_bash")


def validate_ntm_constraints(
    slug: str,
    body: RoleBody,
    ntm: NtmPersonaConfig | None,
) -> None:
    """Enforce NTM slug, transport protocol lint, and static Stage-1 4096-byte cap."""
    effective_slug = ntm.role_slug if ntm is not None and ntm.role_slug is not None else slug
    validate_ntm_role_slug(effective_slug)
    max_bytes = ntm.max_part_bytes if ntm is not None else NTM_MAX_PART_BYTES
    is_static_body = isinstance(body, (MarkdownRoleBody, StructuredRoleBody))
    validate_ntm_body_text(
        role_body_static_source_text(body),
        max_part_bytes=max_bytes,
        check_byte_cap=is_static_body,
    )


__all__ = [
    "validate_ntm_constraints",
    "validate_ro_antigravity",
    "validate_ro_cao",
    "validate_ro_claude",
    "validate_ro_codex",
]
