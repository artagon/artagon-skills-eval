"""Subscription-only CLI LM bridge: billing-guarded env, launch budget, abort latch, redaction."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol

from expression import Error, Ok, Option, Some
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import (
    BillingGuardError,
    CredentialUnavailableError,
    EvalError,
    EvalResult,
    IsolationTamperError,
    QuotaCensoredError,
    VerifierCassetteError,
)
from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.model_spec import parse_optional_model_id
from artagon_eval_core.domain.primitives import (
    ModelId,
    NonNegInt,
    PositiveInt,
    RedactedStr,
    static_redacted_literal,
)
from artagon_eval_core.domain.types import PersistentMap
from artagon_eval_core.ports.effects import (
    FilesystemPort,
    SecretScrubberPort,
    SubprocessPort,
    SubprocessRequest,
    SubprocessResult,
)
from artagon_eval_core.runtime.child_env import ChildEnvBuilder, ChildEnvSpec
from artagon_eval_core.runtime.latch import CampaignAbortLatch, LaunchBudget
from artagon_eval_core.shell.transcript import DecodedTranscript, decode_transcript
from artagon_eval_dspy.lm_profiles import (
    LM_CLI_PROFILES,
    LmCliProfile,
    LmEngineConfig,
    build_lm_argv,
)

__all__ = [
    "LM_CLI_PROFILES",
    "LmCliProfile",
    "LmCompletion",
    "LmEngineConfig",
    "SubscriptionCliLm",
    "build_lm_argv",
    "normalize_model_token",
    "open_subscription_lm",
]

_FATAL_KINDS: Final[frozenset[str]] = frozenset(
    {"billing_guard", "credential_unavailable", "isolation_tamper", "quota_censored"}
)


class LmCompletion(Protocol):
    """Narrow completion port consumed by evaluators and proposers."""

    def complete(self, prompt: str) -> EvalResult[RedactedStr]: ...


def normalize_model_token(raw: str | None) -> EvalResult[NullableOption[ModelId]]:
    """Map `None`, `""`, `"default"`, and `"auto"` to `NOTHING`; never forward a sentinel."""
    return parse_optional_model_id(raw)


def _exit_error(code: int, excerpt: RedactedStr) -> EvalError:
    details: PersistentMap[str, RedactedStr] = HashTrieMap({"excerpt": excerpt})
    match code:
        case 3:
            return CredentialUnavailableError(
                reason_code="lm_cli_credential_unavailable",
                message=static_redacted_literal("Subscription CLI credentials are unavailable"),
                details=details,
            )
        case 4:
            return BillingGuardError(
                reason_code="lm_cli_billing_guard",
                message=static_redacted_literal("Subscription CLI refused metered billing"),
                details=details,
            )
        case 7:
            return QuotaCensoredError(
                reason_code="lm_cli_quota_censored",
                message=static_redacted_literal("Subscription CLI quota exhausted"),
                details=details,
            )
        case _:
            return VerifierCassetteError(
                reason_code="lm_cli_failed",
                message=static_redacted_literal("Subscription CLI LM call failed"),
                details=details,
            )


def _final_text(transcript: DecodedTranscript) -> EvalResult[RedactedStr]:
    if transcript.tool_calls:
        return Error(
            IsolationTamperError(
                reason_code="reflection_tools_not_disabled",
                message=static_redacted_literal("Reflection LM call used tools"),
            )
        )
    match transcript.final_output_text:
        case Some(text) if text.strip():
            return Ok(text)
        case _:
            return Error(
                VerifierCassetteError(
                    reason_code="lm_empty_response",
                    message=static_redacted_literal("Subscription CLI returned no final text"),
                )
            )


@dataclass(frozen=True, slots=True)
class SubscriptionCliLm:
    """Executes one budgeted, latch-guarded, tool-free subscription CLI completion per call."""

    subprocess: SubprocessPort
    scrubber: SecretScrubberPort
    env: PersistentMap[str, str]
    config: LmEngineConfig
    budget: LaunchBudget
    latch: CampaignAbortLatch
    max_cli_launches: PositiveInt

    @property
    def launches_used(self) -> NonNegInt:
        return self.max_cli_launches - self.budget.remaining

    def complete(self, prompt: str) -> EvalResult[RedactedStr]:
        return (
            self.latch.check()
            .bind(lambda _: build_lm_argv(self.config, prompt))
            .bind(lambda command: self.budget.consume().map(lambda _: command))
            .bind(self._run)
            .bind(self._decode)
            .map_error(self._trip_if_fatal)
        )

    def _run(self, command: tuple[tuple[str, ...], Option[str]]) -> EvalResult[SubprocessResult]:
        argv, stdin = command
        request = SubprocessRequest(
            argv=argv,
            cwd=self.config.cwd,
            env=self.env,
            timeout_seconds=self.config.timeout_seconds,
            stdin_text=stdin,
        )
        return self.subprocess.run(request).bind(self._classify)

    def _classify(self, result: SubprocessResult) -> EvalResult[SubprocessResult]:
        if result.returncode == 0 and not result.timed_out:
            return Ok(result)
        excerpt = self.scrubber.scrub_excerpt(stdout_text=result.stdout, stderr_text=result.stderr)
        code = -1 if result.timed_out else result.returncode
        return Error(_exit_error(code, excerpt))

    def _decode(self, result: SubprocessResult) -> EvalResult[RedactedStr]:
        return decode_transcript(self.config.harness, result.stdout, self.scrubber).bind(
            _final_text
        )

    def _trip_if_fatal(self, error: EvalError) -> EvalError:
        if error.kind in _FATAL_KINDS:
            self.latch.trip(error)
        return error


def open_subscription_lm(
    *,
    subprocess: SubprocessPort,
    scrubber: SecretScrubberPort,
    ambient_env: Mapping[str, str],
    config: LmEngineConfig,
    max_cli_launches: PositiveInt,
    latch: CampaignAbortLatch | None = None,
    projected_env: Mapping[str, str] | None = None,
    trial_root: Path | None = None,
    fs: FilesystemPort | None = None,
) -> EvalResult[SubscriptionCliLm]:
    """Build the child env (BillingGuardError exit 4 on any metered var) before any launch."""
    spec = ChildEnvSpec(
        ambient=HashTrieMap(ambient_env), projected=HashTrieMap(projected_env or {})
    )
    builder = ChildEnvBuilder(fs=fs, trial_root=trial_root)
    return builder.build_subscription_env(spec).map(
        lambda env: SubscriptionCliLm(
            subprocess=subprocess,
            scrubber=scrubber,
            env=env,
            config=config,
            budget=LaunchBudget(max_cli_launches),
            latch=latch if latch is not None else CampaignAbortLatch(),
            max_cli_launches=max_cli_launches,
        )
    )
