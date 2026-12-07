"""Subscription-only loopback gateway: one authenticated, budgeted, tool-free reflection call.

Order of checks for every request: abort latch, bearer token, tool-free policy,
body-bound provenance, launch budget. The backend sees only a pre-redacted prompt,
and the caller sees only a redacted response.
"""

from __future__ import annotations

import hmac
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, Literal, Protocol

from expression import NOTHING, Error, Ok, Option, Some
from pydantic import Field

from artagon_eval_core.domain.billing import enforce_subscription_no_metered_env
from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.primitives import (
    HmacKeyId,
    ModelId,
    NonNegInt,
    PositiveFloat,
    PositiveInt,
    RedactedStr,
    static_redacted_literal,
)
from artagon_eval_core.domain.types import FrozenModel, PersistentMap
from artagon_eval_core.plugins.contracts import AdapterRuntimeDeps
from artagon_eval_core.ports.effects import (
    SecretScrubberPort,
    SubprocessRequest,
    SubprocessResult,
)
from artagon_eval_core.runtime.latch import CampaignAbortLatch, LaunchBudget
from artagon_eval_skillopt._common import process_failed, quota_censored, tamper, trip_if_fatal
from artagon_eval_skillopt.provenance import verify_prompt_provenance
from artagon_eval_skillopt.reflect_policy import (
    ReflectMessage,
    ReflectRequest,
    enforce_tool_free_output,
    normalize_model,
    parse_reflect_request,
)

LOOPBACK_HOST: Final = "127.0.0.1"
BEARER_SCHEME: Final = "Bearer"
QUOTA_RETURNCODE: Final = 7
DEFAULT_REFLECT_TIMEOUT_SECONDS: Final = 120.0
CLAUDE_REFLECT_ARGS: Final = (
    "-p",
    "--output-format",
    "stream-json",
    "--verbose",
    "--tools",
    "",
    "--strict-mcp-config",
    "--mcp-config",
    '{"mcpServers":{}}',
    "--setting-sources",
    "",
    "--disable-slash-commands",
    "--no-session-persistence",
)


class GatewayBind(FrozenModel):
    """Loopback-only bind address. Any other host is unrepresentable."""

    host: Literal["127.0.0.1"] = "127.0.0.1"
    port: int = Field(default=0, ge=0, le=65_535)


def parse_bind(host: str, port: int) -> EvalResult[GatewayBind]:
    """Refuse every bind host except the literal IPv4 loopback address."""
    if host != LOOPBACK_HOST or type(port) is not int or not 0 <= port <= 65_535:
        return Error(
            tamper(
                "gateway_non_loopback_bind",
                static_redacted_literal("Gateway binds only 127.0.0.1 with a valid port"),
            )
        )
    return Ok(GatewayBind(port=port))


def mint_session_token(scrubber: SecretScrubberPort) -> str:
    """Mint a per-session bearer token and register it so no log line can carry it."""
    token = secrets.token_urlsafe(32)
    scrubber.register_exact_secrets((token,))
    return token


def authenticate(expected_token: str, authorization: str) -> EvalResult[None]:
    """Constant-time check of an `Authorization: Bearer <token>` header value."""
    scheme, _, presented = authorization.partition(" ")
    matched = hmac.compare_digest(
        presented.encode("utf-8", errors="surrogatepass"), expected_token.encode("utf-8")
    )
    if scheme != BEARER_SCHEME or not expected_token or not matched:
        return Error(
            tamper(
                "gateway_bearer_rejected",
                static_redacted_literal("Gateway bearer token is missing or wrong"),
            )
        )
    return Ok(None)


@dataclass(frozen=True, slots=True)
class ReflectCall:
    """One backend call. The prompt is already redacted."""

    prompt: RedactedStr
    model: Option[ModelId]


class ReflectBackend(Protocol):
    """Adapter-local port for one tool-free subscription CLI reflection."""

    def complete(self, call: ReflectCall) -> EvalResult[str]: ...


class ReflectResponse(FrozenModel):
    text: RedactedStr
    model: NullableOption[ModelId] = NOTHING
    launches_remaining: NonNegInt
    verified_trajectories: PositiveInt
    test_executions: Literal[0] = 0


def render_prompt(messages: tuple[ReflectMessage, ...]) -> str:
    """Join messages with role headings; signed blocks keep their own lines."""
    return "\n\n".join(f"## {message.role}\n{message.content}" for message in messages)


@dataclass(frozen=True, slots=True)
class GatewaySession:
    """Request handler for one optimizer session (token, budget, and latch are per session)."""

    deps: AdapterRuntimeDeps
    key_id: HmacKeyId
    backend: ReflectBackend
    budget: LaunchBudget
    latch: CampaignAbortLatch
    token: str = field(repr=False)
    default_model: Option[ModelId] = NOTHING

    def _reflect(self, request: ReflectRequest) -> EvalResult[ReflectResponse]:
        prompt = render_prompt(request.messages)
        model = request.model if request.model.is_some() else self.default_model
        scrub = self.deps.scrubber.scrub

        def launch(verified: int) -> EvalResult[ReflectResponse]:
            call = ReflectCall(prompt=scrub(prompt), model=model)
            return self.budget.consume().bind(
                lambda remaining: (
                    self.backend.complete(call)
                    .bind(enforce_tool_free_output)
                    .map(
                        lambda text: ReflectResponse(
                            text=scrub(text),
                            model=model.map(lambda item: str(scrub(item))),
                            launches_remaining=remaining,
                            verified_trajectories=verified,
                        )
                    )
                )
            )

        return (
            verify_prompt_provenance(self.deps.custody, self.key_id, prompt)
            .bind(lambda verified: self.latch.check().map(lambda _: verified))
            .bind(launch)
        )

    def admit(self, authorization: str) -> EvalResult[None]:
        """Reject unauthorized callers before accessing campaign state or request bytes."""
        return authenticate(self.token, authorization).bind(lambda _: self.latch.check())

    def handle(self, authorization: str, body: bytes) -> EvalResult[ReflectResponse]:
        """Serve one request; only authenticated failures can abort the campaign."""
        admitted = self.admit(authorization)
        if isinstance(admitted, Error):
            return Error(admitted.error)
        result = parse_reflect_request(body).bind(self._reflect)
        if isinstance(result, Error):
            trip_if_fatal(self.latch, result.error)
        return result


class ReflectCommand(FrozenModel):
    """Reviewed reflection argv. The prompt travels on stdin."""

    argv: tuple[str, ...] = Field(min_length=1)
    model_flag: NullableOption[str] = NOTHING
    timeout_seconds: PositiveFloat = DEFAULT_REFLECT_TIMEOUT_SECONDS


def validate_reflect_command(command: ReflectCommand) -> EvalResult[ReflectCommand]:
    """Require the complete reviewed no-tools invocation before launching."""
    if (
        not Path(command.argv[0]).is_absolute()
        or Path(command.argv[0]).name != "claude"
        or "\0" in command.argv[0]
        or command.argv[1:] != CLAUDE_REFLECT_ARGS
        or command.model_flag.default_value("--model") != "--model"
    ):
        return Error(
            tamper(
                "reflect_command_invalid",
                static_redacted_literal("Reflection requires the reviewed tool-free CLI profile"),
            )
        )
    return Ok(command)


def _completed(result: SubprocessResult) -> EvalResult[str]:
    if result.returncode == QUOTA_RETURNCODE:
        return Error(
            quota_censored(
                "inconclusive_quota_censored",
                static_redacted_literal("Reflection launch was quota censored"),
            )
        )
    if result.timed_out or result.returncode != 0:
        return Error(
            process_failed(
                "reflection_process_failed",
                static_redacted_literal("Reflection subprocess failed or timed out"),
            )
        )
    return Ok(result.stdout)


@dataclass(frozen=True, slots=True)
class SubprocessReflectBackend:
    """Run the tool-free CLI through the subprocess port in a billing-clean child env."""

    deps: AdapterRuntimeDeps
    command: ReflectCommand
    env: PersistentMap[str, str]
    cwd: Path

    def _argv(self, model: Option[ModelId]) -> tuple[str, ...]:
        match self.command.model_flag, model:
            case Some(flag), Some(model_id):
                return (*self.command.argv, flag, model_id)
            case _:
                return self.command.argv

    def _spawn(self, call: ReflectCall, model: Option[ModelId]) -> EvalResult[SubprocessResult]:
        request = SubprocessRequest(
            argv=self._argv(model),
            cwd=self.cwd,
            env=self.env,
            timeout_seconds=self.command.timeout_seconds,
            stdin_text=Some(str(call.prompt)),
        )
        return self.deps.subprocess.run(request)

    def complete(self, call: ReflectCall) -> EvalResult[str]:
        return (
            validate_reflect_command(self.command)
            .bind(lambda _: enforce_subscription_no_metered_env(self.env))
            .bind(lambda _: normalize_model(call.model.default_value(None)))
            .bind(lambda model: self._spawn(call, model))
            .bind(_completed)
        )
