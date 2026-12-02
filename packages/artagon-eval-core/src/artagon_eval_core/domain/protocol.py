"""DraftProtocol -> ResolvedProtocol -> FrozenManifest campaign typestates (pure)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Literal, Self

from expression import NOTHING, Error, Ok, Option, option
from pydantic import Field, StringConstraints, ValidationError, model_validator
from rpds import HashTrieMap

from artagon_eval_core.domain.auth import (
    ApiKeyAuth,
    AuthConfig,
    CampaignBudget as CampaignBudget,
    McpServerSpec,
    subscription_config_clean,
)
from artagon_eval_core.domain.errors import (
    BillingGuardError,
    EvalError,
    EvalResult,
    IsolationTamperError,
    SchemaUsageError,
)
from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.model_spec import (
    JudgeMemberSpec as JudgeMemberSpec,
    JudgeSpec as JudgeSpec,
    ModelSource,
    ResolvedModelEffort,
    fold_effort_into_model,
)
from artagon_eval_core.domain.primitives import (
    SAFE_ID_PATTERN,
    ArmId,
    CampaignId,
    ContractVersion,
    EffortLevel,
    EvalSurface,
    ExecutionMode,
    HarnessName,
    ModelId,
    NonEmptyStr,
    PinMode,
    SafeId,
    SeedUint64,
    Sha256Hex,
    UnitFloat,
    static_redacted_literal,
)
from artagon_eval_core.domain.splits import ProtocolTaskSpec as ProtocolTaskSpec, has_duplicate_ids
from artagon_eval_core.domain.types import FrozenModel, JsonValue, PersistentMap

SafeArmId = Annotated[ArmId, StringConstraints(pattern=SAFE_ID_PATTERN)]
SafeCampaignId = Annotated[CampaignId, StringConstraints(pattern=SAFE_ID_PATTERN)]
AuthMode = Literal["subscription", "api_key"]
_Kind = Literal["schema", "billing", "isolation"]


def _empty_mcp_map() -> HashTrieMap[str, McpServerSpec]:
    return HashTrieMap()


def _empty_json_map() -> HashTrieMap[str, JsonValue]:
    return HashTrieMap()


def _err(kind: _Kind, reason_code: str) -> EvalError:
    msg = static_redacted_literal("Campaign protocol violates a typestate or billing invariant")
    if kind == "billing":
        return BillingGuardError(reason_code=reason_code, message=msg)
    if kind == "isolation":
        return IsolationTamperError(reason_code=reason_code, message=msg)
    return SchemaUsageError(reason_code=reason_code, message=msg)


class ArmSpec(FrozenModel):
    arm_id: SafeArmId
    harness: HarnessName
    auth: AuthConfig
    model: NullableOption[ModelId] = NOTHING
    effort: NullableOption[EffortLevel] = NOTHING
    execution_mode: ExecutionMode = "headless"
    pin_mode: PinMode = "host"
    mcp_servers: PersistentMap[SafeId, McpServerSpec] = Field(default_factory=_empty_mcp_map)
    extra_argv: tuple[str, ...] = ()
    harness_config: PersistentMap[str, JsonValue] = Field(default_factory=_empty_json_map)

    @model_validator(mode="after")
    def _server_keys_match_names(self) -> Self:
        if any(key != server.name for key, server in self.mcp_servers.items()):
            msg = "mcp_servers keys must equal server names"
            raise ValueError(msg)
        return self

    def is_subscription_clean(self) -> bool:
        """True for API-key arms, or subscription arms free of metered env/argv/settings."""
        settings: JsonValue = self.harness_config.get("settings")
        return isinstance(self.auth, ApiKeyAuth) or subscription_config_clean(
            self.mcp_servers, self.extra_argv, settings
        )


class ResolvedArm(FrozenModel):
    """Arm bound to a concrete runtime model with provenance; exposes no override method."""

    spec: ArmSpec
    model: ModelId
    effort: NullableOption[EffortLevel] = NOTHING
    model_source: ModelSource


class _ProtocolCore(FrozenModel):
    schema_version: Literal["harness-eval-protocol/v1"] = "harness-eval-protocol/v1"
    campaign_id: SafeCampaignId
    surface: EvalSurface = "general"
    contract_version: NullableOption[ContractVersion] = NOTHING
    description: NullableOption[str] = NOTHING
    seed: SeedUint64
    pin_mode: PinMode = "nix"
    execution_mode: ExecutionMode = "headless"
    allow_mixed_auth_modes: bool = False
    repetitions: Annotated[int, Field(ge=1, le=1000)] = 1
    cassette_miss_threshold: UnitFloat = 0.0
    budget: CampaignBudget
    judge: JudgeSpec = Field(default_factory=JudgeSpec)
    tasks: tuple[ProtocolTaskSpec, ...] = Field(min_length=1, max_length=1024)

    @model_validator(mode="after")
    def _unique_tasks(self) -> Self:
        if has_duplicate_ids(tuple(t.task_id for t in self.tasks)):
            msg = "duplicate task_id"
            raise ValueError(msg)
        return self

    def core_items(self) -> tuple[tuple[str, object], ...]:
        """Shared top-level fields (excluding stage-specific `arms`) as ordered pairs."""
        return tuple((name, getattr(self, name)) for name in _ProtocolCore.model_fields)


def _validate_stage[M: FrozenModel](
    cls: type[M], core: _ProtocolCore, **extra: object
) -> EvalResult[M]:
    try:
        return Ok(cls.model_validate(dict(core.core_items(), **extra)))
    except ValidationError:
        return Error(_err("schema", "schema_validation_failed"))


def _source_of(resolution: ResolvedModelEffort) -> ModelSource:
    return resolution.model_source


def _resolve_arm(
    arm: ArmSpec, fallbacks: Mapping[str, ResolvedModelEffort]
) -> EvalResult[ResolvedArm]:
    fb = option.of_optional(fallbacks.get(arm.arm_id))
    explicit = arm.model.is_some()
    model: Option[ModelId] = arm.model if explicit else fb.bind(lambda r: r.model)
    source: ModelSource = "explicit"
    if not explicit:
        source = fb.map(_source_of).default_value("cli_default")
    effort: Option[EffortLevel] = (
        arm.effort if arm.effort.is_some() else fb.bind(lambda r: r.effort)
    )
    folded, folded_effort = fold_effort_into_model(arm.harness, model, effort)
    return folded.map(
        lambda m: ResolvedArm(spec=arm, model=m, effort=folded_effort, model_source=source)
    ).to_result(_err("schema", "unresolved_model"))


class DraftProtocol(_ProtocolCore):
    arms: tuple[ArmSpec, ...] = Field(min_length=1, max_length=32)

    @model_validator(mode="after")
    def _unique_arms(self) -> Self:
        if has_duplicate_ids(tuple(a.arm_id for a in self.arms)):
            msg = "duplicate arm_id"
            raise ValueError(msg)
        return self

    def with_arm_override(self, arm_id: ArmId, **updates: object) -> EvalResult[DraftProtocol]:
        """Return a new draft with one arm re-validated after `updates`; never mutates self."""
        if arm_id not in tuple(a.arm_id for a in self.arms):
            return Error(_err("schema", "unknown_arm_id"))
        try:
            arms = tuple(a._evolve(**updates) if a.arm_id == arm_id else a for a in self.arms)
            return Ok(self._evolve(arms=arms))
        except ValidationError:
            return Error(_err("schema", "schema_validation_failed"))

    def uses_api_keys(self) -> bool:
        auths = tuple(a.auth for a in self.arms) + tuple(m.auth for m in self.judge.members())
        return any(isinstance(auth, ApiKeyAuth) for auth in auths)

    def for_skill_eval_surface(self) -> EvalResult[DraftProtocol]:
        """Pin the subscription-only skill_eval surface; any API-key auth fails with exit 4."""
        if self.uses_api_keys():
            return Error(_err("billing", "api_keys_not_allowed"))
        return _validate_stage(DraftProtocol, self, arms=self.arms, surface="skill_eval")

    def check_gates(self, *, allow_api_keys: bool, allow_host_pin: bool) -> EvalResult[None]:
        """First failing surface/billing/mixed-auth/pin gate, in a fixed precedence order."""
        checks: tuple[tuple[bool, _Kind, str], ...] = (
            (_v2_surface_ok(self), "isolation", "holdout_split_contaminated"),
            (_api_keys_ok(self, allow_api_keys), "billing", "api_keys_not_allowed"),
            (_mixed_auth_ok(self), "schema", "mixed_auth_modes_forbidden"),
            (_subscription_clean(self), "billing", "subscription_forbids_metered_config"),
            (self.pin_mode != "host" or allow_host_pin, "schema", "host_pin_not_allowed"),
        )
        failures = tuple(_err(kind, reason) for ok, kind, reason in checks if not ok)
        return Error(failures[0]) if failures else Ok(None)

    def _bind_arms(
        self, fallbacks: Mapping[str, ResolvedModelEffort]
    ) -> EvalResult[ResolvedProtocol]:
        resolved: tuple[ResolvedArm, ...] = ()
        for arm in self.arms:
            match _resolve_arm(arm, fallbacks):
                case Ok(value):
                    resolved = (*resolved, value)
                case Error(err):
                    return Error(err)
        return _validate_stage(ResolvedProtocol, self, arms=resolved)

    def resolve(
        self,
        *,
        fallbacks: Mapping[str, ResolvedModelEffort] | None = None,
        allow_api_keys: bool = False,
        allow_host_pin: bool = False,
    ) -> EvalResult[ResolvedProtocol]:
        """Apply surface/billing/pin gates, then bind every arm to a concrete model."""
        table: Mapping[str, ResolvedModelEffort] = HashTrieMap() if fallbacks is None else fallbacks
        return self.check_gates(allow_api_keys=allow_api_keys, allow_host_pin=allow_host_pin).bind(
            lambda _: self._bind_arms(table)
        )


class ResolvedProtocol(_ProtocolCore):
    arms: tuple[ResolvedArm, ...] = Field(min_length=1, max_length=32)

    def freeze(
        self, manifest_sha256: Sha256Hex, frozen_at_iso: NonEmptyStr
    ) -> EvalResult[FrozenManifest]:
        """Seal this resolved protocol into an immutable manifest without an override surface."""
        return _validate_stage(
            FrozenManifest,
            self,
            arms=self.arms,
            manifest_sha256=manifest_sha256,
            frozen_at_iso=frozen_at_iso,
        )


class FrozenManifest(_ProtocolCore):
    """Immutable frozen campaign manifest; deliberately defines no with_arm_override()."""

    arms: tuple[ResolvedArm, ...] = Field(min_length=1, max_length=32)
    manifest_sha256: Sha256Hex
    frozen_at_iso: NonEmptyStr


def _v2_surface_ok(draft: DraftProtocol) -> bool:
    is_v2 = draft.contract_version.map(lambda v: v == "artagon/skill-evals/v2")
    return not is_v2.default_value(False) or draft.surface == "skill_eval"


def _api_keys_ok(draft: DraftProtocol, allow_api_keys: bool) -> bool:
    return not draft.uses_api_keys() or (allow_api_keys and draft.surface != "skill_eval")


def _mixed_auth_ok(draft: DraftProtocol) -> bool:
    return len(_auth_modes(draft)) < 2 or draft.allow_mixed_auth_modes


def _subscription_clean(draft: DraftProtocol) -> bool:
    return all(arm.is_subscription_clean() for arm in draft.arms)


def _auth_modes(protocol: DraftProtocol | ResolvedProtocol | FrozenManifest) -> frozenset[str]:
    if isinstance(protocol, DraftProtocol):
        return frozenset(a.auth.auth_mode for a in protocol.arms)
    return frozenset(a.spec.auth.auth_mode for a in protocol.arms)


def is_confounded_billing_campaign(
    protocol: DraftProtocol | ResolvedProtocol | FrozenManifest,
) -> bool:
    """Return True when arms span more than one auth_mode."""
    return len(_auth_modes(protocol)) > 1
