"""Shared multiplexer request/receipt models, error mapping, env, and settle polling."""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

from expression import NOTHING, Error, Ok, Some
from pydantic import Field
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult, MultiplexerError
from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.primitives import (
    HarnessName,
    ModelId,
    NonEmptyStr,
    NonNegFloat,
    NonNegInt,
    PositiveFloat,
    RedactedJsonValue,
    RedactedStr,
    static_redacted_literal,
)
from artagon_eval_core.domain.types import FrozenModel, PersistentMap, empty_persistent_map
from artagon_eval_core.ports.effects import (
    FilesystemPort,
    SecretScrubberPort,
    SubprocessPort,
    SubprocessRequest,
    SubprocessResult,
)

MultiplexerName = Literal["ntm", "herdr", "cao", "hcom"]
SettleStatus = Literal["completed", "timeout", "failed"]

MAX_INLINE_PROMPT_BYTES: Final = 12_000
BASE_ENV_KEYS: Final = ("PATH", "LANG", "LC_ALL", "TERM", "USER", "LOGNAME", "SHELL")
NON_SECRET_SESSION_ENV_KEYS: Final = frozenset(
    {
        "ARTHARNESS_DESCRIPTOR",
        "CLAUDE_CONFIG_DIR",
        "CODEX_HOME",
        "COPILOT_HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_STATE_HOME",
        "XDG_CACHE_HOME",
        "XDG_RUNTIME_DIR",
    }
)
SETTLED_STATES: Final = frozenset(
    {"completed", "exited", "stopped", "terminated", "done", "error", "failed"}
)
FAILED_STATES: Final = frozenset({"error", "failed"})
BUSY_STATES: Final = frozenset({"busy", "processing", "working", "running", "active"})
IDLE_STATES: Final = frozenset({"idle", "waiting", "ready"})


class MultiplexerRunRequest(FrozenModel):
    """Inputs for one Tier-2 multiplexed trial; `spawn_env` must already be secret-free."""

    harness: HarnessName
    trial_root: Path
    workspace_dir: Path
    descriptor_path: Path
    shim_path: Path
    prompt: NonEmptyStr
    spawn_env: PersistentMap[str, str] = Field(default_factory=empty_persistent_map)
    model: NullableOption[ModelId] = NOTHING
    timeout_seconds: PositiveFloat = 300.0
    poll_interval_seconds: PositiveFloat = 0.25


class MultiplexerRunReceipt(FrozenModel):
    """Redacted outcome of one multiplexed trial (no raw prompt, env, or token content)."""

    multiplexer: MultiplexerName
    session_name: NonEmptyStr
    status: SettleStatus
    output_text: RedactedStr
    duration_ms: NonNegFloat = 0.0
    polls: NonNegInt = 0
    teardown_ok: bool = True
    socket_name: NullableOption[NonEmptyStr] = NOTHING
    exit_code: NullableOption[int] = NOTHING
    details: PersistentMap[str, RedactedJsonValue] = Field(default_factory=empty_persistent_map)
    redaction_applied: Literal[True] = True


@dataclass(frozen=True, slots=True)
class MultiplexerPorts:
    """Injected effects; `sleep` is replaceable so tests never wait on wall time."""

    subprocess: SubprocessPort
    fs: FilesystemPort
    scrubber: SecretScrubberPort
    sleep: Callable[[float], None] = time.sleep


def multiplexer_error[T](
    reason_code: str, scrubber: SecretScrubberPort, detail: str | None = None
) -> EvalResult[T]:
    """Exit-8 MultiplexerError whose only free text is scrubbed before minting."""
    details: HashTrieMap[str, RedactedJsonValue] = HashTrieMap()
    if detail:
        details = details.insert("detail", scrubber.scrub(detail))
    return Error(
        MultiplexerError(
            reason_code=reason_code,
            message=static_redacted_literal("Multiplexer operation failed"),
            details=details,
        )
    )


def short_digest(value: str, length: int) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:length]


def session_label(request: MultiplexerRunRequest) -> str:
    return f"eval-{short_digest(str(request.descriptor_path), 8)}"


def build_env(
    request: MultiplexerRunRequest, overrides: Mapping[str, str]
) -> HashTrieMap[str, str]:
    """Allowlist base + non-secret session keys from `spawn_env`, then apply overrides."""
    allowed = {*BASE_ENV_KEYS, *NON_SECRET_SESSION_ENV_KEYS}
    env = {key: value for key, value in request.spawn_env.items() if key in allowed}
    env["ARTHARNESS_DESCRIPTOR"] = str(request.descriptor_path)
    env["HOME"] = str(request.trial_root / "home")
    env.update(overrides)
    return HashTrieMap(env)


def non_secret_pairs(request: MultiplexerRunRequest) -> tuple[tuple[str, str], ...]:
    pairs = {"ARTHARNESS_DESCRIPTOR": str(request.descriptor_path)}
    pairs.update((k, v) for k, v in request.spawn_env.items() if k in NON_SECRET_SESSION_ENV_KEYS)
    return tuple(sorted(pairs.items()))


def run_checked(
    ports: MultiplexerPorts,
    name: MultiplexerName,
    argv: tuple[str, ...],
    *,
    cwd: Path,
    env: HashTrieMap[str, str],
    timeout: float,
) -> EvalResult[SubprocessResult]:
    """Run via SubprocessPort; timeouts and non-zero exits map to redacted exit-8 errors."""
    request = SubprocessRequest(argv=argv, cwd=cwd, env=env, timeout_seconds=timeout)
    scrubber = ports.scrubber
    match ports.subprocess.run(request):
        case Error(_):
            return multiplexer_error(f"{name}_exec_failed", scrubber)
        case Ok(result) if result.timed_out:
            return multiplexer_error(f"{name}_command_timeout", scrubber, " ".join(argv[1:3]))
        case Ok(result) if result.returncode != 0:
            excerpt = scrubber.scrub_excerpt(stdout_text=result.stdout, stderr_text=result.stderr)
            return multiplexer_error(f"{name}_command_failed", scrubber, excerpt)
        case Ok(result):
            return Ok(result)


def resolve_executable(
    ports: MultiplexerPorts, name: MultiplexerName, exe: str, path_env: str | None
) -> EvalResult[str]:
    if "/" in exe:
        return Ok(exe)
    match ports.subprocess.which(exe, path_env=path_env):
        case Ok(path):
            return Ok(str(path))
        case Error(_):
            return multiplexer_error(f"{name}_binary_missing", ports.scrubber, exe)


def stage_prompt(
    ports: MultiplexerPorts, request: MultiplexerRunRequest, state_dir: Path
) -> EvalResult[str]:
    """Inline small prompts; spill large ones to a 0600 file and send a pointer instead."""
    if len(request.prompt.encode("utf-8")) <= MAX_INLINE_PROMPT_BYTES:
        return Ok(request.prompt)
    prompt_path = state_dir / "task-prompt.md"
    pointer = (
        f"Read the full task specification from {prompt_path} and complete it in "
        f"{request.workspace_dir}."
    )
    return ports.fs.atomic_write_0600(prompt_path, request.prompt.encode("utf-8")).map(
        lambda _none: pointer
    )


@dataclass(frozen=True, slots=True)
class PollState:
    status: str
    output: str


@dataclass(frozen=True, slots=True)
class SettleOutcome:
    status: SettleStatus
    output: str
    polls: int


def poll_until_settled(
    ports: MultiplexerPorts,
    request: MultiplexerRunRequest,
    poll: Callable[[], EvalResult[PollState]],
) -> EvalResult[SettleOutcome]:
    """Bounded settle loop: settled state, or two idle polls after activity, else timeout."""
    max_polls = max(1, int(request.timeout_seconds / request.poll_interval_seconds))
    saw_activity, idle_count, last_output = False, 0, ""
    for attempt in range(1, max_polls + 1):
        match poll():
            case Error(err):
                return Error(err)
            case Ok(state):
                last_output = state.output
                verdict, saw_activity, idle_count = advance_settle(
                    state.status, saw_activity, idle_count
                )
                if verdict is not None:
                    return Ok(SettleOutcome(verdict, last_output, attempt))
        ports.sleep(request.poll_interval_seconds)
    return Ok(SettleOutcome("timeout", last_output, max_polls))


def advance_settle(
    status: str, saw_activity: bool, idle_count: int
) -> tuple[SettleStatus | None, bool, int]:
    """Pure settle transition: (verdict or None, saw_activity, consecutive idle polls)."""
    low = status.strip().lower()
    if low in SETTLED_STATES:
        return ("failed" if low in FAILED_STATES else "completed"), saw_activity, idle_count
    saw = saw_activity or low in BUSY_STATES
    idle = idle_count + 1 if low in IDLE_STATES else 0
    return ("completed" if saw and idle >= 2 else None), saw, idle


def receipt(
    ports: MultiplexerPorts,
    name: MultiplexerName,
    session_name: str,
    outcome: SettleOutcome,
    *,
    teardown_ok: bool,
    socket_name: str | None = None,
) -> MultiplexerRunReceipt:
    return MultiplexerRunReceipt(
        multiplexer=name,
        session_name=session_name,
        status=outcome.status,
        output_text=ports.scrubber.scrub(outcome.output),
        polls=outcome.polls,
        teardown_ok=teardown_ok,
        socket_name=Some(socket_name) if socket_name else NOTHING,
    )
