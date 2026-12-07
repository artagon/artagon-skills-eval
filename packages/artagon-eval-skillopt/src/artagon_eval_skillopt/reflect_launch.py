"""Prepare the reviewed tool-free subscription CLI in a private workspace."""

from __future__ import annotations

import platform
from dataclasses import dataclass
from pathlib import Path

from expression import Error, Ok, Some
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import (
    BillingGuardError,
    CredentialUnavailableError,
    EvalResult,
)
from artagon_eval_core.domain.primitives import static_redacted_literal
from artagon_eval_core.domain.types import JsonValue, PersistentMap
from artagon_eval_core.plugins.contracts import AdapterRuntimeDeps
from artagon_eval_core.runtime.child_env import ChildEnvBuilder, ChildEnvSpec
from artagon_eval_core.shell.cassette_io import parse_json_text
from artagon_eval_core.shell.materializer_auth import AuthProbe, preflight_subscription_auth
from artagon_eval_core.shell.transcript import DecodedTranscript, decode_transcript
from artagon_eval_core.shell.workspace import TrialLayout
from artagon_eval_skillopt._common import process_failed
from artagon_eval_skillopt.gateway import (
    CLAUDE_REFLECT_ARGS,
    ReflectCall,
    ReflectCommand,
    SubprocessReflectBackend,
)
from artagon_eval_skillopt.reflect_policy import enforce_tool_free_output


def _json_strings(document: JsonValue) -> tuple[str, ...]:
    pending: list[JsonValue] = [document]
    strings: list[str] = []
    while pending:
        value = pending.pop()
        if isinstance(value, str):
            if value:
                strings.append(value)
        elif isinstance(value, HashTrieMap):
            pending.extend(value.values())
        elif isinstance(value, tuple):
            pending.extend(value)
    return tuple(strings)


def _credential_missing() -> CredentialUnavailableError:
    return CredentialUnavailableError(
        reason_code="claude_subscription_missing",
        message=static_redacted_literal("Claude subscription credentials are unavailable"),
    )


def _separated(state: str) -> EvalResult[None]:
    if state == "separated":
        return Ok(None)
    return Error(
        BillingGuardError(
            reason_code="reflect_metered_keyring_visible",
            message=static_redacted_literal("Reflection requires a separated subscription store"),
        )
    )


def _response_text(text: str, deps: AdapterRuntimeDeps) -> EvalResult[str]:
    def final(decoded: DecodedTranscript) -> EvalResult[str]:
        if decoded.skipped_lines or decoded.tool_calls or decoded.final_output_text.is_none():
            return Error(
                process_failed(
                    "reflect_response_invalid",
                    static_redacted_literal("Reflection CLI returned an invalid transcript"),
                )
            )
        return Ok(str(decoded.final_output_text.value))

    return decode_transcript("claude", text, deps.scrubber).bind(final)


def _copy_credentials(
    deps: AdapterRuntimeDeps,
    layout: TrialLayout,
    path: Path,
    env: PersistentMap[str, str],
) -> EvalResult[PersistentMap[str, str]]:
    def copy(data: bytes) -> EvalResult[PersistentMap[str, str]]:
        if path.name == ".credentials.json":
            try:
                document = parse_json_text(data.decode("utf-8"))
            except UnicodeDecodeError:
                return Error(_credential_missing())
            if isinstance(document, Error):
                return Error(_credential_missing())
            deps.scrubber.register_exact_secrets(_json_strings(document.ok))
        return deps.fs.atomic_write_0600(layout.harness_home / path.name, data).map(lambda _: env)

    return deps.fs.read_regular_bytes(path, max_bytes=1_048_576).bind(copy)


def _project_token(
    deps: AdapterRuntimeDeps,
    env: PersistentMap[str, str],
    child_var: str,
    token: str,
) -> PersistentMap[str, str]:
    deps.scrubber.register_exact_secrets((token,))
    return env.update(((child_var, token),))


@dataclass(frozen=True, slots=True)
class ClaudeReflectBackend:
    runner: SubprocessReflectBackend
    deps: AdapterRuntimeDeps

    def complete(self, call: ReflectCall) -> EvalResult[str]:
        return self.runner.complete(call).bind(
            lambda text: _response_text(str(text), self.deps).bind(enforce_tool_free_output)
        )


def _credential_env(
    deps: AdapterRuntimeDeps,
    layout: TrialLayout,
    ambient: PersistentMap[str, str],
    env: PersistentMap[str, str],
) -> EvalResult[PersistentMap[str, str]]:
    home = ambient.get("HOME")
    if not home or not Path(home).is_absolute():
        return Error(_credential_missing())
    probe = AuthProbe(
        ambient,
        platform.system(),
        Path(home),
        lambda name: Ok(ambient[name]) if ambient.get(name) else Error(_credential_missing()),
    )
    source = preflight_subscription_auth("claude", probe)
    if isinstance(source, Error):
        return Error(source.error)
    match source.ok.credential_path, source.ok.token_name, source.ok.child_env_var:
        case Some(path), _, _:
            return _copy_credentials(deps, layout, path, env)
        case _, Some(name), Some(child_var):
            token = ambient.get(name)
            if not token:
                return Error(_credential_missing())
            return Ok(_project_token(deps, env, child_var, token))
        case _:
            return Error(_credential_missing())


def prepare_claude_reflection(
    deps: AdapterRuntimeDeps, layout: TrialLayout, ambient: PersistentMap[str, str]
) -> EvalResult[ClaudeReflectBackend]:
    projected = HashTrieMap(
        {
            "HOME": str(layout.home),
            "CLAUDE_CONFIG_DIR": str(layout.harness_home),
            "TMPDIR": str(layout.tmp),
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        }
    )
    builder = ChildEnvBuilder(fs=deps.fs, trial_root=layout.root)

    def wire(env: PersistentMap[str, str]) -> EvalResult[ClaudeReflectBackend]:
        return deps.subprocess.which("claude", path_env=env.get("PATH", "")).map(
            lambda binary: ClaudeReflectBackend(
                SubprocessReflectBackend(
                    deps,
                    ReflectCommand(
                        argv=(str(binary), *CLAUDE_REFLECT_ARGS), model_flag=Some("--model")
                    ),
                    env,
                    layout.workspace,
                ),
                deps,
            )
        )

    return (
        builder.build_subscription_env(ChildEnvSpec(ambient=ambient, projected=projected))
        .bind(
            lambda env: (
                deps.keyring.check_subscription_store_separation("claude")
                .bind(_separated)
                .bind(lambda _: _credential_env(deps, layout, ambient, env))
            )
        )
        .bind(wire)
    )
