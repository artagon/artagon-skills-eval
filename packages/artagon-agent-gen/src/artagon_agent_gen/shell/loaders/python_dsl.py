"""TOCTOU-free, .pyc-proof, trust-gated, subprocess-isolated Python DSL loader ([OPUS-3]).

Source bytes are read once via ``O_NOFOLLOW`` ``dir_fd`` (regular, single-link,
owner-checked, non-group/world-writable), audit-logged to ``sys.stderr``, and
executed inside a clean ``python3 -P -I -B`` subprocess with scrubbed ``env={}``,
``RLIMIT_CPU=2s`` (plus Linux ``RLIMIT_AS``), and an ``8 s`` wall-clock timeout.
Wire JSON returned by the worker is strictly re-validated by host Pydantic models.
"""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Final, cast

from pydantic import BaseModel, ValidationError

from artagon_agent_gen.domain.agents.spec import AgentBundle
from artagon_agent_gen.domain.collections import JsonValue, pmap_from
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.primitives import RawSha256Hex, SafeRelPath, Sha256Hex
from artagon_agent_gen.domain.result import (
    AgentResult,
    Error,
    ok,
    unwrap_or_raise,
)
from artagon_agent_gen.domain.validation_errors import validation_error_details
from artagon_agent_gen.shell._fs_io import DEFAULT_MAX_READ_BYTES
from artagon_agent_gen.shell.loaders._dsl_fs import (
    emit_dsl_audit_event,
    parse_python_spec_ref,
    read_confined_dsl_bytes,
)
from artagon_agent_gen.shell.loaders._dsl_proc import run_bounded_dsl_worker
from artagon_agent_gen.shell.loaders._dsl_types import DslDomain
from artagon_agent_gen.shell.loaders.mcp import strict_json_loads

#: Wall-clock watchdog. RLIMIT_CPU=2s still hard-caps CPU burn inside the worker; the extra
#: headroom only absorbs interpreter start-up and scheduler latency on loaded hosts.
WORKER_WALL_TIMEOUT_SEC: Final[float] = 8.0
_WORKER_MODULE: Final[str] = "artagon_agent_gen.shell.loaders.dsl_worker"


def _to_json_value(value: object) -> JsonValue:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (list, tuple)):
        items = cast("list[object] | tuple[object, ...]", value)
        return tuple(_to_json_value(item) for item in items)
    if isinstance(value, Mapping):
        mapping = cast("Mapping[object, object]", value)
        return pmap_from({str(k): _to_json_value(v) for k, v in mapping.items()})
    return str(value)


def _freeze_worker_details(raw: object) -> Mapping[str, JsonValue] | None:
    if not isinstance(raw, Mapping):
        return None
    mapping = cast("Mapping[object, object]", raw)
    return {str(k): _to_json_value(v) for k, v in mapping.items()}


def _decode_worker_error(resp: Mapping[str, object]) -> DomainError:
    raw_exit = resp.get("exit_code")
    raw_reason = resp.get("reason_code")
    raw_msg = resp.get("message")
    try:
        exit_code = ExitCode(int(raw_exit)) if isinstance(raw_exit, int) else ExitCode.VALIDATION
    except ValueError:
        exit_code = ExitCode.VALIDATION
    if exit_code is ExitCode.OK:
        exit_code = ExitCode.VALIDATION
    try:
        reason = (
            ReasonCode(str(raw_reason))
            if isinstance(raw_reason, str)
            else ReasonCode.VALIDATION_FAILED
        )
    except ValueError:
        reason = ReasonCode.VALIDATION_FAILED
    msg = raw_msg if isinstance(raw_msg, str) and raw_msg else "Python DSL worker execution failed"
    return DomainError(
        msg,
        exit_code=exit_code,
        reason_code=reason,
        details=_freeze_worker_details(resp.get("details")),
    )


def _run_isolated_worker(
    source_bytes: bytes,
    *,
    rel_path: SafeRelPath,
    display_path: str,
    entrypoint: str | None,
    domain: DslDomain,
    timeout_sec: float,
) -> object:
    req = json.dumps(
        {
            "source_b64": base64.b64encode(source_bytes).decode("ascii"),
            "rel_path": str(rel_path),
            "display_path": display_path,
            "entrypoint": entrypoint,
            "domain": domain,
        },
        sort_keys=True,
    )
    outcome = run_bounded_dsl_worker(
        _WORKER_MODULE,
        req,
        timeout_sec=timeout_sec,
        max_stdout_bytes=DEFAULT_MAX_READ_BYTES,
    )
    if outcome.returncode != 0:
        raise DomainError(
            "Python DSL worker terminated abnormally (CPU/memory limit or signal)",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )
    try:
        stdout_text = outcome.stdout_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise DomainError(
            "Python DSL worker returned non-UTF-8 wire response",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        ) from exc
    parsed = strict_json_loads(stdout_text)
    if not isinstance(parsed, Mapping):
        raise DomainError(
            "Python DSL worker returned malformed wire response",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    resp = cast("Mapping[str, object]", parsed)
    if resp.get("ok") is not True:
        raise _decode_worker_error(resp)
    return resp.get("payload")


def _validate_dsl_payload[ModelT: BaseModel](
    payload: object,
    *,
    domain: DslDomain,
    model_cls: type[ModelT],
) -> ModelT:
    try:
        return model_cls.model_validate(payload)
    except ValidationError as exc:
        raise DomainError(
            f"Python DSL produced an invalid {domain} specification",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
            details=validation_error_details(exc, model_cls),
        ) from exc


def load_python_dsl_for_domain[ModelT: BaseModel](
    spec_ref: str | Path,
    *,
    domain: DslDomain,
    model_cls: type[ModelT],
    project_root: Path,
    trust_python_dsl: bool = False,
    timeout_sec: float = WORKER_WALL_TIMEOUT_SEC,
) -> AgentResult[tuple[ModelT, Sha256Hex]]:
    """Load and host-validate any 5-domain spec from confined `.py[:fn]` via isolated subprocess."""
    if trust_python_dsl is not True:
        return Error(
            DomainError(
                "Python DSL execution refused without explicit --allow-python-dsl operator trust",
                exit_code=ExitCode.TRUST_DENIED,
                reason_code=ReasonCode.DSL_TRUST_REQUIRED,
            )
        )
    try:
        dsl_path, attr_name = parse_python_spec_ref(spec_ref)
        if dsl_path.suffix.lower() != ".py":
            return Error(
                DomainError(
                    "Python DSL source must have a .py extension",
                    exit_code=ExitCode.VALIDATION,
                    reason_code=ReasonCode.SCHEMA_PARSE_ERROR,
                )
            )
        rel_path, source_bytes = read_confined_dsl_bytes(dsl_path, project_root)
        digest = RawSha256Hex(hashlib.sha256(source_bytes).hexdigest())
        display_path = f"<dsl:{rel_path}>"
        emit_dsl_audit_event(rel_path, str(digest), attr_name)
        payload = _run_isolated_worker(
            source_bytes,
            rel_path=rel_path,
            display_path=display_path,
            entrypoint=attr_name,
            domain=domain,
            timeout_sec=timeout_sec,
        )
        validated = _validate_dsl_payload(payload, domain=domain, model_cls=model_cls)
    except DomainError as exc:
        return Error(exc)
    return ok((validated, digest))


def load_python_dsl(
    spec_ref: str | Path,
    *,
    project_root: Path,
    trust_python_dsl: bool = False,
) -> AgentBundle:
    """Load an AgentBundle from confined `.py[:fn]` via isolated subprocess worker."""
    loaded = unwrap_or_raise(
        load_python_dsl_for_domain(
            spec_ref,
            domain="agents",
            model_cls=AgentBundle,
            project_root=project_root,
            trust_python_dsl=trust_python_dsl,
        )
    )
    return loaded[0]


__all__ = [
    "WORKER_WALL_TIMEOUT_SEC",
    "load_python_dsl",
    "load_python_dsl_for_domain",
    "parse_python_spec_ref",
]
