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
from artagon_eval_core.shell.workspace import TrialLayout
from artagon_eval_skillopt._common import process_failed
from artagon_eval_skillopt.gateway import (
    CLAUDE_REFLECT_ARGS,
    ReflectCall,
    ReflectCommand,
    SubprocessReflectBackend,
)
from artagon_eval_skillopt.reflect_policy import enforce_tool_free_output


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


def _response_text(document: JsonValue) -> EvalResult[str]:
    if isinstance(document, HashTrieMap) and document.get("is_error") is False:
        result = document.get("result")
        if isinstance(result, str):
            return Ok(result)
    return Error(
        process_failed(
            "reflect_response_invalid",
            static_redacted_literal("Reflection CLI returned an invalid result frame"),
        )
    )


@dataclass(frozen=True, slots=True)
class ClaudeReflectBackend:
    runner: SubprocessReflectBackend

    def complete(self, call: ReflectCall) -> EvalResult[str]:
        malformed: EvalResult[JsonValue] = Error(
            process_failed(
                "reflect_response_invalid",
                static_redacted_literal("Reflection CLI returned invalid JSON"),
            )
        )
        return (
            self.runner.complete(call)
            .bind(enforce_tool_free_output)
            .bind(lambda text: parse_json_text(text).or_else(malformed))
            .bind(_response_text)
        )


def _credential_env(
    deps: AdapterRuntimeDeps,
    layout: TrialLayout,
    ambient: PersistentMap[str, str],
    env: PersistentMap[str, str],
) -> EvalResult[PersistentMap[str, str]]:
    def read_token(name: str) -> EvalResult[str]:
        token = ambient.get(name)
        return Ok(token) if token else Error(_credential_missing())

    def project(source: PersistentMap[str, str]) -> PersistentMap[str, str]:
        deps.scrubber.register_exact_secrets(tuple(source.values()))
        return env.update(source.items())

    home = ambient.get("HOME")
    if not home or not Path(home).is_absolute():
        return Error(_credential_missing())
    probe = AuthProbe(ambient, platform.system(), Path(home), read_token)
    source = preflight_subscription_auth("claude", probe)
    if isinstance(source, Error):
        return Error(source.error)
    match source.ok.credential_path, source.ok.token_name, source.ok.child_env_var:
        case Some(path), _, _:
            return (
                deps.fs.read_regular_bytes(path, max_bytes=1_048_576)
                .bind(lambda data: deps.fs.atomic_write_0600(layout.harness_home / path.name, data))
                .map(lambda _: env)
            )
        case _, Some(name), Some(child_var):
            return read_token(name).map(lambda token: project(HashTrieMap({child_var: token})))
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
                )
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
