"""Isolated `python3 -P -I -B` subprocess worker executing confined Python DSL specs.

Reads one JSON request from ``sys.stdin``, applies POSIX CPU (and Linux address-space)
resource limits, compiles and evaluates the DSL source in memory (zero ``.pyc`` files),
and writes one canonical wire JSON response to ``sys.stdout``.
"""

from __future__ import annotations

import base64
import builtins
import io
import json
import resource
import sys
from collections.abc import Mapping
from types import CodeType, MappingProxyType
from typing import Final, cast

from pydantic import BaseModel, ValidationError

from artagon_agent_gen.domain.agents.builder import AgentBuilder
from artagon_agent_gen.domain.agents.spec import AgentBundle, AgentTemplate
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.hooks.models import HookBundle
from artagon_agent_gen.domain.mcp.bundle import McpBundleSpec
from artagon_agent_gen.domain.primitives import RawKebabSlug
from artagon_agent_gen.domain.skills.names import to_portable_skill_name
from artagon_agent_gen.domain.skills.template import SkillBundle, SkillTemplate
from artagon_agent_gen.domain.templates.bundle import PluginBundle
from artagon_agent_gen.domain.validation_errors import validation_error_details
from artagon_agent_gen.shell._fs_io import DEFAULT_MAX_READ_BYTES
from artagon_agent_gen.shell.loaders._dsl_types import DslDomain
from artagon_agent_gen.shell.loaders._dsl_wire import (
    error_envelope as _error_envelope,
    serialize_dsl_wire_value,
)

WORKER_CPU_LIMIT_SEC: Final[int] = 2
WORKER_LINUX_AS_LIMIT_BYTES: Final[int] = 256 * 1024 * 1024
MAX_WORKER_STDIN_BYTES: Final[int] = DEFAULT_MAX_READ_BYTES * 2
_DEFAULT_ENTRYPOINTS: Final[tuple[str, ...]] = (
    "build_bundle",
    "BUNDLE",
    "build_agent",
    "build_mcp",
    "build_hooks",
    "build_skills",
    "build_plugin",
)
_DOMAIN_MODELS: Final[Mapping[str, type[BaseModel]]] = MappingProxyType(
    {
        "agents": AgentBundle,
        "mcp": McpBundleSpec,
        "hooks": HookBundle,
        "skills": SkillBundle,
        "plugins": PluginBundle,
    }
)


def _set_clamped_limit(res_id: int, limit_val: int) -> None:
    _, hard = resource.getrlimit(res_id)
    effective = limit_val if hard == resource.RLIM_INFINITY else min(limit_val, hard)
    resource.setrlimit(res_id, (effective, effective))


def apply_worker_resource_limits() -> None:
    """Enforce fail-closed POSIX CPU/core limits (and Linux RLIMIT_AS) before DSL execution."""
    _set_clamped_limit(resource.RLIMIT_CPU, WORKER_CPU_LIMIT_SEC)
    _set_clamped_limit(resource.RLIMIT_CORE, 0)
    if sys.platform.startswith("linux"):
        _set_clamped_limit(resource.RLIMIT_AS, WORKER_LINUX_AS_LIMIT_BYTES)


def _coerce_domain_output(domain: str, result: object) -> object:
    if domain == "agents":
        if isinstance(result, AgentBundle):
            return result
        if isinstance(result, AgentBuilder):
            built = result.build()
            return AgentBundle(name=RawKebabSlug(str(built.slug)), agents=(built,))
        if isinstance(result, AgentTemplate):
            return AgentBundle(name=RawKebabSlug(str(result.slug)), agents=(result,))
    elif domain == "skills" and isinstance(result, SkillTemplate):
        slug = RawKebabSlug(str(to_portable_skill_name(result.frontmatter.name)))
        return SkillBundle(name=slug, skills=(result,))
    expected = _DOMAIN_MODELS.get(domain)
    if expected is not None and isinstance(result, expected):
        return result
    if isinstance(result, Mapping):
        return cast("Mapping[object, object]", result)
    raise DomainError(
        f"Python DSL entrypoint returned an unexpected object type for domain '{domain}'",
        exit_code=ExitCode.VALIDATION,
        reason_code=ReasonCode.VALIDATION_FAILED,
    )


def _resolve_entrypoint(namespace: dict[str, object], explicit: str | None) -> object:
    if explicit is not None:
        if explicit in namespace:
            return namespace[explicit]
    else:
        for candidate in _DEFAULT_ENTRYPOINTS:
            if candidate in namespace:
                return namespace[candidate]
    raise DomainError(
        "Python DSL module does not expose the expected entrypoint",
        exit_code=ExitCode.VALIDATION,
        reason_code=ReasonCode.VALIDATION_FAILED,
    )


def _eval_compiled_dsl(
    code: CodeType,
    display_path: str,
    entrypoint: str | None,
    domain: str,
) -> dict[str, object]:
    namespace: dict[str, object] = {
        "__name__": "_artagon_agent_gen_user_dsl",
        "__file__": display_path,
        "__package__": None,
        "__builtins__": builtins,
    }
    try:
        exec(code, namespace)  # noqa: S102  # nosec B102
        target = _resolve_entrypoint(namespace, entrypoint)
        raw_result = target() if callable(target) else target
        wire = serialize_dsl_wire_value(_coerce_domain_output(domain, raw_result))
    except DomainError as exc:
        return _error_envelope(
            str(exc),
            exit_code=exc.exit_code,
            reason_code=exc.reason_code,
            details=cast("Mapping[str, object]", exc.to_dict().get("details", {})),
        )
    except ValidationError as exc:
        model_cls = _DOMAIN_MODELS.get(domain, AgentBundle)
        return _error_envelope(
            f"Python DSL produced an invalid {domain} specification",
            details=cast("Mapping[str, object]", validation_error_details(exc, model_cls)),
        )
    except MemoryError:
        return _error_envelope(
            "Python DSL exceeded worker memory budget",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )
    except Exception:  # noqa: BLE001
        return _error_envelope("Python DSL entrypoint execution failed")
    return {"ok": True, "payload": wire}


def _syntax_error_details(rel_path: str | None, exc: SyntaxError) -> dict[str, object]:
    details: dict[str, object] = {}
    if rel_path:
        details["file"] = rel_path
    if exc.lineno is not None and exc.lineno >= 1:
        details["line"] = exc.lineno
    if exc.offset is not None and exc.offset >= 1:
        details["column"] = exc.offset
    return details


def _parse_worker_request(
    request: Mapping[str, object],
) -> tuple[str, str, str | None, str | None, str] | None:
    source_b64 = request.get("source_b64")
    display_path = request.get("display_path")
    rel_path = request.get("rel_path")
    entrypoint = request.get("entrypoint")
    domain = request.get("domain")
    if (
        not isinstance(source_b64, str)
        or not isinstance(display_path, str)
        or not isinstance(domain, str)
        or (rel_path is not None and not isinstance(rel_path, str))
        or (entrypoint is not None and not isinstance(entrypoint, str))
    ):
        return None
    return source_b64, display_path, rel_path, entrypoint, domain


def execute_worker_request(request: Mapping[str, object]) -> dict[str, object]:
    """Compile, execute, and serialize one confined Python DSL worker request."""
    parsed = _parse_worker_request(request)
    if parsed is None:
        return _error_envelope("Malformed Python DSL worker request")
    source_b64, display_path, rel_path, entrypoint, domain = parsed
    source_bytes = base64.b64decode(source_b64.encode("ascii"))
    try:
        code = compile(source_bytes, display_path, "exec", dont_inherit=True)
    except (SyntaxError, ValueError) as exc:
        details = (
            _syntax_error_details(rel_path, exc)
            if isinstance(exc, SyntaxError)
            else ({"file": rel_path} if rel_path else {})
        )
        return _error_envelope(
            "Python DSL source failed to compile",
            reason_code=ReasonCode.SCHEMA_PARSE_ERROR,
            details=details,
        )
    return _eval_compiled_dsl(code, display_path, entrypoint, domain)


def _write_wire_response(stream: io.TextIOBase, response: Mapping[str, object]) -> None:
    _ = stream.write(json.dumps(response, sort_keys=True, allow_nan=False) + "\n")
    stream.flush()


def _dispatch_stdin_request() -> dict[str, object]:
    try:
        raw_in = sys.stdin.read(MAX_WORKER_STDIN_BYTES + 1)
        if len(raw_in.encode("utf-8")) > MAX_WORKER_STDIN_BYTES:
            return _error_envelope(
                "Python DSL worker request exceeded maximum wire byte limit",
                exit_code=ExitCode.POLICY,
                reason_code=ReasonCode.POLICY_VIOLATION,
            )
        parsed = cast("object", json.loads(raw_in))
        if not isinstance(parsed, Mapping):
            return _error_envelope("Python DSL worker request must be a JSON object")
        return execute_worker_request(cast("Mapping[str, object]", parsed))
    except Exception:  # noqa: BLE001
        return _error_envelope("Python DSL worker failed to decode request")


def main() -> int:
    """Entrypoint for `python3 -P -I -B -m artagon_agent_gen.shell.loaders.dsl_worker`."""
    real_stdout = cast("io.TextIOBase", sys.stdout)
    sys.stdout = io.StringIO()
    try:
        apply_worker_resource_limits()
    except (OSError, ValueError):
        _write_wire_response(
            real_stdout,
            _error_envelope(
                "Python DSL worker failed to enforce required resource limits",
                exit_code=ExitCode.POLICY,
                reason_code=ReasonCode.POLICY_VIOLATION,
            ),
        )
        return int(ExitCode.POLICY)
    _write_wire_response(real_stdout, _dispatch_stdin_request())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "WORKER_CPU_LIMIT_SEC",
    "WORKER_LINUX_AS_LIMIT_BYTES",
    "DslDomain",
    "apply_worker_resource_limits",
    "execute_worker_request",
    "main",
    "serialize_dsl_wire_value",
]
