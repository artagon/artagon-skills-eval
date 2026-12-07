"""Pure blind-judge sanitization, leak canary, and vendor-blind panel policy (zero I/O)."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final, Literal, Self

from expression import Error, Ok
from pydantic import model_validator

from artagon_eval_core.domain.errors import EvalResult, IsolationTamperError, SchemaUsageError
from artagon_eval_core.domain.primitives import (
    NonEmptyStr,
    PositiveInt,
    RedactedStr,
    VendorFamily,
    static_redacted_literal,
)
from artagon_eval_core.domain.types import FrozenModel

VENDOR_PLACEHOLDER: Final[str] = "[REDACTED_VENDOR]"
CANDIDATE_PLACEHOLDER: Final[str] = "[CANDIDATE]"
WORKSPACE_PLACEHOLDER: Final[str] = "<WORKSPACE>"
TRIAL_ROOT_PLACEHOLDER: Final[str] = "<TRIAL_ROOT>"
BLIND_PLACEHOLDERS: Final[tuple[str, ...]] = (
    VENDOR_PLACEHOLDER,
    CANDIDATE_PLACEHOLDER,
    WORKSPACE_PLACEHOLDER,
    TRIAL_ROOT_PLACEHOLDER,
)
MIN_CANARY_SECRET_LENGTH: Final[int] = 6
MIN_JUDGE_PANEL_SIZE: Final[int] = 3
DEFAULT_VENDOR_BILLING_TOKENS: Final[tuple[str, ...]] = (
    "anthropic",
    "claude-code",
    "claude_code",
    "claude",
    "sonnet",
    "opus",
    "haiku",
    "fable",
    "openai",
    "chatgpt",
    "codex",
    "gpt-6",
    "gpt-5",
    "gpt-4",
    "astra",
    "sol",
    "terra",
    "luna",
    "antigravity_cli",
    "antigravity-cli",
    "antigravity",
    "deepmind",
    "gemini",
    "carbon",
    "argon",
    "neon",
    "hydrogen",
    "agy",
    "github-copilot",
    "copilot_cli",
    "copilot-cli",
    "copilot",
    "grok",
    "mai-code",
    "kimi-code",
    "kimi_cli",
    "kimi-cli",
    "kimi",
    "moonshot",
    "subscription_oauth",
    "forced_login_method",
    "anthropic_api_key",
    "openai_api_key",
    "gemini_api_key",
    "google_api_key",
    "copilot_provider_api_key",
    "kimi_api_key",
    "moonshot_api_key",
    "claude_eval_oauth_token",
)
_EVAL_TMP_PATH_PATTERN: Final[str] = (
    r"(?:/private)?/(?:var/tmp|tmp)/art-(?:eval|htrc|dbus)-[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_./-]+)?"
)

CanaryReason = Literal[
    "judge_canary_secret_leak",
    "judge_canary_path_leak",
    "judge_canary_id_leak",
    "judge_canary_model_leak",
    "judge_canary_vendor_leak",
]


@dataclass(frozen=True, slots=True)
class _Rule:
    """One blinding rule: a regex, its replacement placeholder, and its canary reason code."""

    pattern: str
    placeholder: str
    reason: CanaryReason


class BlindSanitizationInput(FrozenModel):
    """Secret-scrubbed subject text plus every identifier a blind judge must not see.

    `text` must come from the secret scrubber (`RedactedStr`). The shell injects resolved paths;
    this module never touches the filesystem. Vendor words already present in `baseline_texts`
    (task prompt, rubric) stay visible because they do not identify the subject arm.
    """

    text: RedactedStr
    workspace_paths: tuple[NonEmptyStr, ...] = ()
    trial_root_paths: tuple[NonEmptyStr, ...] = ()
    candidate_ids: tuple[NonEmptyStr, ...] = ()
    model_names: tuple[NonEmptyStr, ...] = ()
    baseline_texts: tuple[str, ...] = ()
    vendor_tokens: tuple[NonEmptyStr, ...] = DEFAULT_VENDOR_BILLING_TOKENS

    @model_validator(mode="after")
    def _validate_placeholder_safe(self) -> Self:
        if _leak_reasons(" ".join(BLIND_PLACEHOLDERS), _rules(self)):
            msg = "blinding tokens must not match inside a blind-judge placeholder"
            raise ValueError(msg)
        return self


class BlindPayload(FrozenModel):
    """Sanitized judge payload that passed the leak canary; build it with `build_blind_payload`."""

    text: str
    canary_verified: Literal[True] = True


class VendorBlindVerdict(FrozenModel):
    """Proof that no judge vendor family equals a subject arm vendor family."""

    judge_families: tuple[VendorFamily, ...]
    subject_families: tuple[VendorFamily, ...]
    panel_size: PositiveInt
    vendor_blind: Literal[True] = True


def _longest_first(tokens: Iterable[str]) -> tuple[str, ...]:
    unique = frozenset(stripped for token in tokens if (stripped := token.strip()))
    return tuple(sorted(unique, key=lambda token: (-len(token), token)))


def _bounded(token: str) -> str:
    """Alphanumeric-bounded, so `_` and `-` joins such as `claude_session` still match."""
    return rf"(?<![A-Za-z0-9])(?i:{re.escape(token)})(?![A-Za-z0-9])"


def _path_rules(request: BlindSanitizationInput) -> tuple[_Rule, ...]:
    workspaces = frozenset(request.workspace_paths)
    paths = _longest_first((*request.workspace_paths, *request.trial_root_paths))
    return tuple(
        _Rule(
            re.escape(path),
            WORKSPACE_PLACEHOLDER if path in workspaces else TRIAL_ROOT_PLACEHOLDER,
            "judge_canary_path_leak",
        )
        for path in paths
        if path != "/"
    )


def _rules(request: BlindSanitizationInput) -> tuple[_Rule, ...]:
    """Ordered blinding rules: paths, eval temp paths, candidate ids, models, vendor tokens."""
    baseline = "\n".join(request.baseline_texts).lower()
    path_rules = _path_rules(request)
    tmp_rule = _Rule(_EVAL_TMP_PATH_PATTERN, TRIAL_ROOT_PLACEHOLDER, "judge_canary_path_leak")
    id_rules = tuple(
        _Rule(_bounded(token), CANDIDATE_PLACEHOLDER, "judge_canary_id_leak")
        for token in _longest_first(request.candidate_ids)
    )
    model_rules = tuple(
        _Rule(_bounded(token), VENDOR_PLACEHOLDER, "judge_canary_model_leak")
        for token in _longest_first(request.model_names)
        if token.lower() not in baseline
    )
    vendor_rules = tuple(
        _Rule(_bounded(token), VENDOR_PLACEHOLDER, "judge_canary_vendor_leak")
        for token in _longest_first(request.vendor_tokens)
        if re.search(_bounded(token), baseline) is None
    )
    return (*path_rules, tmp_rule, *id_rules, *model_rules, *vendor_rules)


def _leak_reasons(text: str, rules: tuple[_Rule, ...]) -> tuple[CanaryReason, ...]:
    return tuple(rule.reason for rule in rules if re.search(rule.pattern, text) is not None)


def sanitize_for_blind_judge(request: BlindSanitizationInput) -> str:
    """Replace paths, candidate ids, model names, and vendor tokens with fixed placeholders.

    One left-to-right pass applies every rule, so an inserted placeholder is never rewritten.
    """
    rules = _rules(request)
    keep = "|".join(re.escape(placeholder) for placeholder in BLIND_PLACEHOLDERS)
    groups = (f"(?P<keep>{keep})", *(f"(?P<r{i}>{rule.pattern})" for i, rule in enumerate(rules)))

    def replace(match: re.Match[str]) -> str:
        group = match.lastgroup
        if group is None or group == "keep":
            return match.group(0)
        return rules[int(group[1:])].placeholder

    return re.sub("|".join(groups), replace, str(request.text))


def verify_blind_payload_canary(
    text: str, request: BlindSanitizationInput, *, secret_canaries: tuple[str, ...] = ()
) -> EvalResult[None]:
    """Fail closed with `IsolationTamperError` (exit 5) when `text` still leaks blinded material.

    Checks, in order: secret canaries of 6 or more characters, paths, candidate ids, model names,
    and vendor tokens. `secret_canaries` are compared only; they are never stored or reported.
    """
    secret_leak = any(
        len(secret.strip()) >= MIN_CANARY_SECRET_LENGTH and secret.strip() in text
        for secret in secret_canaries
    )
    secret_reasons: tuple[CanaryReason, ...] = ("judge_canary_secret_leak",) if secret_leak else ()
    reasons = (*secret_reasons, *_leak_reasons(text, _rules(request)))
    if reasons:
        message = static_redacted_literal("Blind judge payload failed the leak canary")
        return Error(IsolationTamperError(reason_code=reasons[0], message=message))
    return Ok(None)


def build_blind_payload(
    request: BlindSanitizationInput, *, secret_canaries: tuple[str, ...] = ()
) -> EvalResult[BlindPayload]:
    """Sanitize, then verify the canary; only a clean payload becomes a `BlindPayload`."""
    text = sanitize_for_blind_judge(request)
    checked = verify_blind_payload_canary(text, request, secret_canaries=secret_canaries)
    return checked.map(lambda _: BlindPayload(text=text))


def assert_vendor_blind_judge(
    *, judge_families: tuple[VendorFamily, ...], subject_families: tuple[VendorFamily, ...]
) -> EvalResult[VendorBlindVerdict]:
    """Require a full judge panel whose vendor families are disjoint from every subject arm.

    `judge_families` holds one entry per panel member. An empty `subject_families` fails closed,
    because blindness cannot be proven without the subject vendors.
    """
    if len(judge_families) < MIN_JUDGE_PANEL_SIZE:
        message = static_redacted_literal("Judge panel needs at least 3 judges")
        return Error(SchemaUsageError(reason_code="judge_panel_too_small", message=message))
    if not subject_families:
        message = static_redacted_literal("Subject arm vendor families are required")
        return Error(SchemaUsageError(reason_code="judge_subject_vendor_unknown", message=message))
    if frozenset(judge_families) & frozenset(subject_families):
        message = static_redacted_literal("A judge shares a vendor family with a subject arm")
        return Error(SchemaUsageError(reason_code="judge_vendor_conflict", message=message))
    return Ok(
        VendorBlindVerdict(
            judge_families=judge_families,
            subject_families=subject_families,
            panel_size=len(judge_families),
        )
    )
