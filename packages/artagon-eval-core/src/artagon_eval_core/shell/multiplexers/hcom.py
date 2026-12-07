"""HCOM coordination gate: read-only operator hook verification and coordinated trial run."""

from __future__ import annotations

from pathlib import Path
from typing import Final, Literal

from expression import NOTHING, Error, Ok, Some
from pydantic import Field
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.primitives import HarnessName, PositiveFloat, RedactedJsonValue
from artagon_eval_core.domain.types import FrozenModel, PersistentMap, empty_persistent_map
from artagon_eval_core.ports.effects import SubprocessRequest
from artagon_eval_core.shell.multiplexers.common import (
    MultiplexerPorts,
    MultiplexerRunReceipt,
    SettleStatus,
    multiplexer_error,
    resolve_executable,
    run_checked,
)
from artagon_eval_core.shell.transcript.common import (
    JsonObject,
    get_str,
    is_object,
    is_sequence,
    load_json,
)

CoordinationMode = Literal["single_agent", "hcom_multi_agent"]
_TRUTHY: Final = frozenset({"installed", "configured", "active", "enabled", "ok", "ready", "true"})
_FLAG_KEYS: Final = ("installed", "configured", "enabled", "active", "ok")
_SECTIONS: Final = ("hooks", "clients", "harnesses", "integrations")


class HcomTrialRequest(FrozenModel):
    """A caller-built trial argv plus the coordination switches that select HCOM gating."""

    argv: tuple[str, ...] = Field(min_length=1)
    cwd: Path
    project_root: Path
    env: PersistentMap[str, str] = Field(default_factory=empty_persistent_map)
    timeout_seconds: PositiveFloat = 300.0
    trial_root: NullableOption[Path] = NOTHING
    execution_mode: str = "headless"
    multi_agent: bool = False
    hcom_enabled: bool = False
    required_harnesses: tuple[HarnessName, ...] = ()
    coordinator_script: NullableOption[Path] = NOTHING


class HcomHookStatus(FrozenModel):
    configured_harnesses: tuple[str, ...]
    missing_harnesses: tuple[str, ...]


def requires_hcom_coordination(
    execution_mode: str = "headless", *, multi_agent: bool = False, hcom_enabled: bool = False
) -> bool:
    return multi_agent or hcom_enabled or execution_mode.strip().lower() == "hcom"


def _entry_on(value: object) -> bool:
    if value is True:
        return True
    if isinstance(value, str):
        return value.strip().lower() in _TRUTHY
    return is_object(value) and any(value.get(key) is True for key in _FLAG_KEYS)


def configured_harnesses(status: JsonObject) -> frozenset[str]:
    """Harness names reported as configured in `hooks|clients|harnesses|integrations`."""
    found: set[str] = set()
    for section in _SECTIONS:
        value = status.get(section)
        if is_object(value):
            found.update(str(k) for k, v in value.items() if _entry_on(v))
        elif is_sequence(value):
            found.update(name for item in value if (name := _list_item_name(item)))
    return frozenset(found)


def _list_item_name(item: object) -> str | None:
    """A bare string names a configured harness; a mapping needs no false-only flags."""
    if isinstance(item, str):
        return item
    if not is_object(item):
        return None
    flagged = any(key in item for key in _FLAG_KEYS)
    return get_str(item, "harness", "client", "name") if not flagged or _entry_on(item) else None


def _status_argv(
    ports: MultiplexerPorts, request: HcomTrialRequest, hcom_bin: str
) -> EvalResult[tuple[str, ...]]:
    script = request.coordinator_script.default_value(
        request.project_root / "scripts" / "hcom-coordinator.sh"
    )
    if ports.fs.sha256_regular_file(script).is_ok():
        return Ok(("bash", str(script), "status", "--json"))
    return (
        resolve_executable(ports, "hcom", hcom_bin, request.env.get("PATH"))
        .map(lambda exe: (exe, "status", "--json"))
        .or_else_with(lambda _e: multiplexer_error("hcom_coordinator_unavailable", ports.scrubber))
    )


def _judge(
    ports: MultiplexerPorts, request: HcomTrialRequest, stdout: str
) -> EvalResult[HcomHookStatus]:
    doc = load_json(stdout).default_value(None)
    if not is_object(doc):
        return multiplexer_error("hcom_status_invalid_json", ports.scrubber)
    if doc.get("ok") is False or doc.get("configured") is False:
        return multiplexer_error("hcom_hooks_unconfigured", ports.scrubber)
    configured = configured_harnesses(doc)
    missing = tuple(h for h in request.required_harnesses if h not in configured)
    if missing:
        return multiplexer_error("hcom_hooks_unconfigured", ports.scrubber, ",".join(missing))
    return Ok(HcomHookStatus(configured_harnesses=tuple(sorted(configured)), missing_harnesses=()))


def verify_hcom_operator_hooks(
    ports: MultiplexerPorts, request: HcomTrialRequest, *, hcom_bin: str = "hcom"
) -> EvalResult[HcomHookStatus]:
    """Read-only gate: `.hcom/config.toml` must exist and status must cover every harness."""
    hcom_dir = request.project_root / ".hcom"
    env = request.env.insert("HCOM_PROJECT_ROOT", str(request.project_root)).insert(
        "HCOM_DIR", str(hcom_dir)
    )
    profile = ports.fs.read_regular_utf8(hcom_dir / "config.toml")
    if profile.is_error():
        return multiplexer_error("hcom_profile_unconfigured", ports.scrubber)
    return (
        _status_argv(ports, request, hcom_bin)
        .bind(
            lambda argv: run_checked(
                ports, "hcom", argv, cwd=request.project_root, env=env, timeout=10.0
            ).or_else_with(
                lambda _e: multiplexer_error("hcom_coordinator_unavailable", ports.scrubber)
            )
        )
        .bind(lambda result: _judge(ports, request, result.stdout))
    )


def _stage_trial_profile(
    ports: MultiplexerPorts, request: HcomTrialRequest
) -> EvalResult[HashTrieMap[str, str]]:
    match request.trial_root:
        case Some(root):
            target = root / ".hcom"
            return (
                ports.fs.read_regular_bytes(request.project_root / ".hcom" / "config.toml")
                .bind(
                    lambda data: ports.fs.create_private_dir_0700(target).bind(
                        lambda _d: ports.fs.atomic_write_0600(target / "config.toml", data)
                    )
                )
                .map(lambda _n: request.env.insert("HCOM_DIR", str(target)))
            )
        case _:
            return Ok(request.env)


def _execute(
    ports: MultiplexerPorts,
    request: HcomTrialRequest,
    env: HashTrieMap[str, str],
    mode: CoordinationMode,
) -> EvalResult[MultiplexerRunReceipt]:
    sub = SubprocessRequest(
        argv=request.argv, cwd=request.cwd, env=env, timeout_seconds=request.timeout_seconds
    )
    match ports.subprocess.run(sub):
        case Error(_):
            return multiplexer_error("hcom_trial_exec_failed", ports.scrubber)
        case Ok(result):
            status: SettleStatus = (
                "timeout"
                if result.timed_out
                else ("completed" if result.returncode == 0 else "failed")
            )
            details: HashTrieMap[str, RedactedJsonValue] = HashTrieMap(
                {"coordination_mode": ports.scrubber.scrub(mode)}
            )
            return Ok(
                MultiplexerRunReceipt(
                    multiplexer="hcom",
                    session_name=mode,
                    status=status,
                    output_text=ports.scrubber.scrub_excerpt(
                        stdout_text=result.stdout, stderr_text=result.stderr
                    ),
                    duration_ms=result.duration_ms,
                    exit_code=Some(result.returncode),
                    details=details,
                )
            )


def run_hcom_trial(
    request: HcomTrialRequest, ports: MultiplexerPorts, *, hcom_bin: str = "hcom"
) -> EvalResult[MultiplexerRunReceipt]:
    """Single-agent trials run directly; multi-agent trials must first pass the hook gate."""
    if not requires_hcom_coordination(
        request.execution_mode, multi_agent=request.multi_agent, hcom_enabled=request.hcom_enabled
    ):
        return _execute(ports, request, request.env, "single_agent")
    return (
        verify_hcom_operator_hooks(ports, request, hcom_bin=hcom_bin)
        .bind(lambda _status: _stage_trial_profile(ports, request))
        .bind(lambda env: _execute(ports, request, env, "hcom_multi_agent"))
    )
