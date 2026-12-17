"""Pure CAO v2.5.4 provider capability matrices and MCP/codexConfig validators."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Final, Literal, assert_never

from pydantic import StrictBool, StrictInt, StrictStr

from artagon_agent_gen.domain.base import FiniteFloat
from artagon_agent_gen.domain.mcp.servers import (
    McpServerSpec,
    SseMcpServer,
    StdioMcpServer,
    StreamableHttpMcpServer,
)
from artagon_agent_gen.domain.security.secrets import (
    EnvRefValue,
    LiteralSecretValue,
    McpSecretOrRef,
)
from artagon_agent_gen.shims.paths import is_loopback_host

type CaoProvider = Literal[
    "kiro_cli",
    "claude_code",
    "codex",
    "kimi_cli",
    "copilot_cli",
    "opencode_cli",
    "hermes",
    "cursor_cli",
    "antigravity_cli",
    "omp",
    "grok_cli",
    "mcode",
    "mock_cli",
]
type CaoPermissionMode = Literal["default", "acceptEdits", "plan", "auto", "bypassPermissions"]
type CaoCodexScalar = StrictBool | StrictInt | FiniteFloat | StrictStr

CAO_PROMPT_ONLY_PROVIDERS: Final[tuple[CaoProvider, ...]] = (
    "antigravity_cli",
    "codex",
    "kimi_cli",
    "mcode",
    "omp",
)
CAO_HTTP_MCP_PROVIDERS: Final[tuple[CaoProvider, ...]] = (
    "antigravity_cli",
    "claude_code",
    "codex",
    "grok_cli",
    "kimi_cli",
)
CAO_SSE_MCP_PROVIDERS: Final[tuple[CaoProvider, ...]] = ("claude_code", "grok_cli")
CAO_HEADER_CAPABLE_PROVIDERS: Final[tuple[CaoProvider, ...]] = (
    "antigravity_cli",
    "claude_code",
    "codex",
    "grok_cli",
    "mcode",
)

_CODEX_KEY_RE: Final[re.Pattern[str]] = re.compile(r"\A[A-Za-z0-9_.-]+\Z")
_CAO_MAX_HEADERS: Final[int] = 32


def is_loopback_mcp_ops_url(url: str) -> bool:
    """Return True iff url targets a loopback host at the /mcp/ops mount path."""
    _, sep, rest = url.partition("://")
    if not sep:
        return False
    authority, _, path_and_query = rest.partition("/")
    path = "/" + path_and_query.split("?", 1)[0]
    host = (
        (authority.split("]", 1)[0] + "]")
        if authority.startswith("[")
        else authority.split(":", 1)[0]
    )
    return is_loopback_host(host) and path.rstrip("/") == "/mcp/ops"


def validate_cao_codex_config(
    codex_config: Mapping[str, CaoCodexScalar],
    permission_mode: CaoPermissionMode | None,
) -> None:
    """Validate CAO codexConfig keys and approval-mode escalation rules."""
    for key, val in codex_config.items():
        if _CODEX_KEY_RE.fullmatch(key) is None:
            raise ValueError("Invalid CAO codexConfig key format")
        is_approval = key == "default_tools_approval_mode" or (
            key.startswith("mcp_servers.") and key.endswith(".approval_mode")
        )
        if is_approval and val != "prompt" and permission_mode != "bypassPermissions":
            raise ValueError("CAO codexConfig approval override requires bypassPermissions")


def _validate_cao_bearer_auth(
    srv: StreamableHttpMcpServer | SseMcpServer,
    *,
    is_ops: bool,
) -> None:
    if srv.bearer_token_env_var is None:
        return
    if str(srv.bearer_token_env_var).startswith("CAO_"):
        raise ValueError("CAO MCP auth cannot reference reserved CAO_* env vars")
    if is_ops:
        raise ValueError("Authorization is forbidden on loopback /mcp/ops mount")


def _validate_cao_header_entry(name: str, ref: McpSecretOrRef, *, is_ops: bool) -> None:
    match ref:
        case LiteralSecretValue():
            raise ValueError("CAO HTTP MCP headers require zero-secret EnvRefValue entries")
        case EnvRefValue():
            if str(ref.env_var).startswith("CAO_"):
                raise ValueError("CAO HTTP MCP headers cannot reference reserved CAO_* env vars")
            if is_ops and name.casefold() == "authorization":
                raise ValueError("Authorization header is forbidden on loopback /mcp/ops mount")
            return
    assert_never(ref)


def _validate_cao_remote_headers(
    provider: CaoProvider,
    srv: StreamableHttpMcpServer | SseMcpServer,
) -> None:
    is_ops = is_loopback_mcp_ops_url(srv.url)
    _validate_cao_bearer_auth(srv, is_ops=is_ops)
    if not srv.headers:
        return
    if provider not in CAO_HEADER_CAPABLE_PROVIDERS:
        raise ValueError("CAO provider does not support HTTP MCP headers")
    if len(srv.headers) > _CAO_MAX_HEADERS:
        raise ValueError("CAO HTTP MCP headers exceed max 32 entries")
    for name, ref in srv.headers.items():
        _validate_cao_header_entry(str(name), ref, is_ops=is_ops)


def validate_cao_mcp_server(provider: CaoProvider, srv: McpServerSpec) -> None:
    """Validate one unified McpServerSpec against CAO v2.5.4 provider and secret rules."""
    if isinstance(srv, StdioMcpServer):
        if any(isinstance(val, LiteralSecretValue) for val in srv.env.values()):
            raise ValueError("CAO stdio MCP env forbids LiteralSecretValue entries")
        return
    if isinstance(srv, StreamableHttpMcpServer) and provider not in CAO_HTTP_MCP_PROVIDERS:
        raise ValueError("CAO provider does not support native HTTP MCP servers")
    if isinstance(srv, SseMcpServer) and provider not in CAO_SSE_MCP_PROVIDERS:
        raise ValueError("CAO provider does not support SSE MCP servers")
    _validate_cao_remote_headers(provider, srv)


__all__ = [
    "CAO_HEADER_CAPABLE_PROVIDERS",
    "CAO_HTTP_MCP_PROVIDERS",
    "CAO_PROMPT_ONLY_PROVIDERS",
    "CAO_SSE_MCP_PROVIDERS",
    "CaoCodexScalar",
    "CaoPermissionMode",
    "CaoProvider",
    "is_loopback_mcp_ops_url",
    "validate_cao_codex_config",
    "validate_cao_mcp_server",
]
