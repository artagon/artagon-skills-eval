"""Catalog-driven MCP fleet policy gates: disabled servers, scope boundaries, stdio trust."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from artagon_agent_gen.domain.config.scope import UserScope
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.mcp.bundle import McpBundleScope
from artagon_agent_gen.domain.mcp.fleet import DEFAULT_MCP_FLEET_POLICY, McpFleetPolicy
from artagon_agent_gen.domain.mcp.policy import (
    ActiveMcpServerKey,
    McpPolicySpec,
    collect_policy_permission_servers,
)
from artagon_agent_gen.domain.mcp.servers import McpServerSpec, StdioMcpServer
from artagon_agent_gen.shell.bootstrap import AppContext


def assert_fleet_scope_gates(
    scope: McpBundleScope | None, names: Sequence[str], fleet: McpFleetPolicy
) -> None:
    """Reject fleet-disabled servers in any scope and project-only servers in user scope."""
    disabled = fleet.disabled_names()
    if any(name in disabled for name in names):
        raise DomainError(
            "MCP server is disabled by fleet policy",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )
    project_only = fleet.project_only_names()
    if isinstance(scope, UserScope) and any(name in project_only for name in names):
        raise DomainError(
            "Project-only MCP servers are forbidden in user scope",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )


def assert_scope_and_trust_gates(
    scope: McpBundleScope,
    selected_servers: Mapping[ActiveMcpServerKey, McpServerSpec],
    server_names: Sequence[str],
    policy: McpPolicySpec,
    ctx: AppContext,
    fleet: McpFleetPolicy = DEFAULT_MCP_FLEET_POLICY,
) -> None:
    """Enforce fleet policy boundaries and project-scope stdio operator trust [OPUS-2]."""
    all_names = (*server_names, *collect_policy_permission_servers(policy))
    assert_fleet_scope_gates(scope, all_names, fleet)
    if isinstance(scope, UserScope):
        return
    has_stdio = any(isinstance(srv, StdioMcpServer) for srv in selected_servers.values())
    if has_stdio and not ctx.trust_project_stdio_mcp:
        raise DomainError(
            "Project-scope stdio MCP server requires --allow-project-stdio-mcp",
            exit_code=ExitCode.TRUST_DENIED,
            reason_code=ReasonCode.STDIO_MCP_TRUST_REQUIRED,
        )


__all__ = ["assert_fleet_scope_gates", "assert_scope_and_trust_gates"]
