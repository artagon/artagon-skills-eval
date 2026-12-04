"""Frozen data contracts and slug normalization for deterministic trial planning."""

from __future__ import annotations

import re
from typing import Annotated, Final, Literal

from expression import NOTHING
from pydantic import Field

from artagon_eval_core.domain import auth as au
from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.primitives import (
    CatalogHarnessName,
    EffortLevel,
    ModelId,
    NonEmptyStr,
    NonNegInt,
    PositiveInt,
    RelativeRepoPath,
    SafeId,
    Sha256Hex,
    TrialId,
)
from artagon_eval_core.domain.types import FrozenModel, PersistentMap, empty_persistent_map

DEFAULT_PATH: Final[str] = "/usr/bin:/bin:/usr/sbin:/sbin"
TLS_ENV_KEYS: Final[tuple[str, ...]] = (
    "SSL_CERT_FILE",
    "REQUESTS_CA_BUNDLE",
    "NODE_EXTRA_CA_CERTS",
)
IDENTITY_ENV_KEYS: Final[tuple[str, ...]] = (
    "USER",
    "LOGNAME",
    "TMPDIR",
    "__CF_USER_TEXT_ENCODING",
)
PASSTHROUGH_ENV_KEYS: Final[frozenset[str]] = frozenset(
    ("PATH", "LANG", "TERM", *TLS_ENV_KEYS, *IDENTITY_ENV_KEYS)
)
_AGENT_SLUG_RE: Final[re.Pattern[str]] = re.compile(r"[^a-zA-Z0-9_-]+")
RawText = Annotated[str, Field(min_length=1)]


class PinnedBinaryIdentity(FrozenModel):
    real_binary: NonEmptyStr
    sha256: Sha256Hex
    size: NonNegInt
    mtime_ns: NonNegInt
    effective_pin_mode: NonEmptyStr


class TrialPlanRequest(FrozenModel):
    """Resolved planner inputs. `host_env` holds only `PASSTHROUGH_ENV_KEYS` values; ambient
    secret values stay out of the domain and only their names appear in `host_env_names`."""

    trial_id: TrialId
    prompt: RawText
    model: ModelId
    effort: NullableOption[EffortLevel] = NOTHING
    auth: au.AuthConfig
    binary: PinnedBinaryIdentity
    trial_root: NonEmptyStr
    home_dir: NonEmptyStr
    harness_home_dir: NonEmptyStr
    shim_bin_dir: NonEmptyStr
    workspace_dir: NonEmptyStr
    trace_dir: NonEmptyStr
    host_env: PersistentMap[str, str] = Field(default_factory=empty_persistent_map)
    host_env_names: frozenset[str] = frozenset()
    injected_env: PersistentMap[str, str] = Field(default_factory=empty_persistent_map)
    mcp_servers: tuple[au.McpServerSpec, ...] = ()
    system_prompt_mode: Literal["default", "append", "replace"] = "default"
    system_prompt_text: NullableOption[RawText] = NOTHING
    agent_name: NullableOption[NonEmptyStr] = NOTHING
    plugin_dirs: tuple[NonEmptyStr, ...] = ()
    max_calls: NullableOption[PositiveInt] = NOTHING
    otlp_endpoint: NullableOption[NonEmptyStr] = NOTHING
    extra_args: tuple[str, ...] = ()


class PlannedMcpServer(FrozenModel):
    """One trial MCP config entry; the adapter composes the cassette proxy argv."""

    name: SafeId
    transport: Literal["stdio", "http", "cassette_replay", "cassette_record"]
    command: tuple[str, ...] = ()
    url: NullableOption[NonEmptyStr] = NOTHING
    cassette_path: NullableOption[RelativeRepoPath] = NOTHING
    env: PersistentMap[str, str] = Field(default_factory=empty_persistent_map)


class TrialPlan(FrozenModel):
    """Deterministic spawn plan; `secret_env_keys` are names the spawner fills from the vault."""

    trial_id: TrialId
    harness: CatalogHarnessName
    binary: PinnedBinaryIdentity
    argv: tuple[str, ...]
    cwd: NonEmptyStr
    env: PersistentMap[str, str]
    secret_env_keys: tuple[str, ...]
    scrubbed_env_keys: tuple[str, ...]
    mcp_servers: tuple[PlannedMcpServer, ...] = ()
    mcp_config_path: NullableOption[NonEmptyStr] = NOTHING
    system_prompt_path: NullableOption[NonEmptyStr] = NOTHING


def sanitize_agent_slug(raw: str) -> str:
    """Lower-case `[a-z0-9_-]` agent slug; an empty result becomes `eval-agent`."""
    return _AGENT_SLUG_RE.sub("-", raw).strip("-").lower() or "eval-agent"
