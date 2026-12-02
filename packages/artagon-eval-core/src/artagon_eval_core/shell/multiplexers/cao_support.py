"""CAO ports, eval agent profiles, and loopback-origin validation for the ephemeral server."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Final, Literal, Protocol
from urllib.parse import urlsplit

from expression import Ok
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import HarnessName, ModelId
from artagon_eval_core.ports.effects import SecretScrubberPort
from artagon_eval_core.shell.multiplexers.common import multiplexer_error
from artagon_eval_core.shell.transcript.common import get_obj, get_str, is_object

OPERATOR_CAO_DEFAULT_PORT: Final = 9889
MAX_CAO_INPUT_QUERY_BYTES: Final = 8000
EVAL_CAO_PROFILES: Final[Mapping[HarnessName, tuple[str, str]]] = MappingProxyType(
    {
        "claude": ("claude_eval", "claude_code"),
        "codex": ("codex_eval", "codex"),
        "agy": ("agy_eval", "antigravity_cli"),
        "copilot": ("copilot_eval", "copilot_cli"),
    }
)
ALLOWED_TOOLS: Final = (
    "fs_read",
    "fs_list",
    "execute_bash",
    "exec_command",
    "write_stdin",
    "fs_*",
    "apply_patch",
)
HttpMethod = Literal["GET", "POST", "DELETE"]


@dataclass(frozen=True, slots=True)
class CaoServerHandle:
    pid: int
    origin: str


@dataclass(frozen=True, slots=True)
class CaoHttpResponse:
    status: int
    body: object


class CaoServerPort(Protocol):
    """Launches/terminates the per-trial `cao-server` process group (never the operator's)."""

    def start(
        self, argv: tuple[str, ...], *, env: HashTrieMap[str, str], cwd: Path, log_path: Path
    ) -> EvalResult[CaoServerHandle]: ...

    def stop(self, handle: CaoServerHandle) -> bool: ...


class CaoHttpPort(Protocol):
    """Loopback-only, proxy-free, redirect-free, size-capped JSON HTTP client."""

    def request(
        self,
        method: HttpMethod,
        url: str,
        *,
        token: str,
        body: Mapping[str, object] | None,
        timeout: float,
    ) -> EvalResult[CaoHttpResponse]: ...


@dataclass(frozen=True, slots=True)
class CaoPorts:
    server: CaoServerPort
    http: CaoHttpPort
    allocate_port: Callable[[], int]
    mint_token: Callable[[], str]


def verify_loopback_origin(origin: str, scrubber: SecretScrubberPort) -> EvalResult[str]:
    """Accept only `http://127.0.0.1:<1024..65535>` and never the operator's port 9889."""
    parts = urlsplit(origin)
    if parts.scheme != "http" or parts.hostname != "127.0.0.1" or parts.path not in ("", "/"):
        return multiplexer_error("cao_non_loopback_origin", scrubber, origin)
    port = parts.port
    if port == OPERATOR_CAO_DEFAULT_PORT:
        return multiplexer_error("cao_operator_port_forbidden", scrubber)
    if port is None or not 1024 <= port <= 65_535:
        return multiplexer_error("cao_bad_origin", scrubber, origin)
    return Ok(f"http://127.0.0.1:{port}")


def render_eval_profile(harness: HarnessName, model: ModelId | None) -> tuple[str, str]:
    """Return `(file name, markdown)` for the eval agent profile of `harness`."""
    profile, provider = EVAL_CAO_PROFILES[harness]
    lines = [
        "---",
        f"name: {json.dumps(profile)}",
        f"description: {json.dumps(f'Evaluation agent for {harness}')}",
        *([f"model: {json.dumps(model)}"] if model else []),
        'permissionMode: "acceptEdits"',
        f"provider: {json.dumps(provider)}",
        'role: "developer"',
        "provider_init_timeout: 90",
        f"allowedTools: {json.dumps(list(ALLOWED_TOOLS))}",
        "mcpServers: {}",
        "---",
        "",
        "Complete the task in the working directory.",
        "",
    ]
    return f"{profile}.md", "\n".join(lines)


def status_text(body: object) -> str:
    return (get_str(body, "status", "state") if is_object(body) else None) or "unknown"


def body_str(body: object, *keys: str) -> str | None:
    """First non-empty string at `keys`, also accepting a nested `{key: {"id": ...}}`."""
    if not is_object(body):
        return None
    for key in keys:
        found = get_str(body, key) or get_str(get_obj(body, key), "id")
        if found:
            return found
    return None
