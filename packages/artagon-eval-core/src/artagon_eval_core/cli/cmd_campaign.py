"""Resolve protocols, freeze digests, dispatch campaigns, and run paired analysis."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer
from expression import Error, Ok

from artagon_eval_core.cli.cmd_trace import analyze, persist_model, status, verify_manifest
from artagon_eval_core.cli.overlays import (
    OverlayLayer,
    OverlayTarget,
    ResolvedOverlayConfig,
    load_model,
    model_fallbacks,
    override_arm,
    protocol_digest,
)
from artagon_eval_core.cli.services import (
    CampaignDir,
    CliServices,
    ConfigDir,
    RepoRoot,
    RunRequest,
    billing_check,
    complete,
    get_runtime_context,
    invalid,
    load_overlays,
    standalone_app,
    target_for,
    unavailable,
)
from artagon_eval_core.domain.auth import AuthConfig, HttpMcpServer, StdioMcpServer
from artagon_eval_core.domain.errors import EvalResult, MutationScope, parse_model
from artagon_eval_core.domain.model_spec import ModelSource
from artagon_eval_core.domain.primitives import HarnessName
from artagon_eval_core.domain.protocol import DraftProtocol, FrozenManifest, ResolvedProtocol
from artagon_eval_core.domain.schedule import build_abba_schedule
from artagon_eval_core.domain.types import FrozenModel, PersistentMap

ManifestOption = Annotated[Path | None, typer.Option("--manifest", "--protocol")]
OverridesOption = Annotated[list[str] | None, typer.Option("--arm-override")]


class ProtocolPolicy(FrozenModel):
    allow_api_keys: bool = False
    allow_live_mcp: bool = False
    allow_host_pin: bool = False
    subscription_only: bool = False
    arm_overrides: tuple[str, ...] = ()


class FreezeReceipt(FrozenModel):
    campaign_id: str
    manifest_sha256: str
    model_sources: tuple[ModelSource, ...]

    @classmethod
    def from_manifest(cls, manifest: FrozenManifest) -> FreezeReceipt:
        sources: tuple[ModelSource, ...] = tuple(arm.model_source for arm in manifest.arms)
        return cls(
            campaign_id=manifest.campaign_id,
            manifest_sha256=manifest.manifest_sha256,
            model_sources=sources,
        )


class PreflightStatus(FrozenModel):
    campaign_id: str | None = None
    credentials_checked: bool = False
    overlay_provenance: PersistentMap[str, OverlayLayer]


def auth_subjects(draft: DraftProtocol) -> tuple[tuple[HarnessName, AuthConfig], ...]:
    return (
        *((arm.harness, arm.auth) for arm in draft.arms),
        *((judge.harness, judge.auth) for judge in draft.judge.members()),
    )


def _live_mcp_enabled(draft: DraftProtocol) -> bool:
    servers = (server for arm in draft.arms for server in arm.mcp_servers.values())
    return any(
        isinstance(server, HttpMcpServer)
        or (isinstance(server, StdioMcpServer) and server.mode == "live")
        for server in servers
    )


def resolve_draft(
    draft: DraftProtocol,
    config: ResolvedOverlayConfig,
    services: CliServices,
    policy: ProtocolPolicy,
) -> EvalResult[ResolvedProtocol]:
    for raw in policy.arm_overrides:
        updated = override_arm(draft, raw)
        if isinstance(updated, Error):
            return Error(updated.error)
        draft = updated.ok
    billing = billing_check(
        services,
        subscription_only=policy.subscription_only,
        allow_api_keys=policy.allow_api_keys,
        subscription=any(auth.auth_mode == "subscription" for _, auth in auth_subjects(draft)),
    )
    if isinstance(billing, Error):
        return Error(billing.error)
    if not policy.allow_live_mcp and _live_mcp_enabled(draft):
        return Error(invalid("live_mcp_requires_opt_in"))
    from artagon_eval_core.shell.model_policy import reject_banned_models  # deferred: shell graph

    return draft.resolve(
        fallbacks=model_fallbacks(draft, config),
        allow_api_keys=policy.allow_api_keys,
        allow_host_pin=policy.allow_host_pin,
    ).bind(reject_banned_models)


def protocol_path(target: OverlayTarget, manifest: Path | None) -> Path:
    return target.repo_root / (manifest or Path("protocol.json"))


def _as_draft(frozen: FrozenManifest) -> EvalResult[DraftProtocol]:
    return parse_model(
        DraftProtocol, dict(frozen.core_items(), arms=tuple(a.spec for a in frozen.arms))
    )


def preflight_result(
    target: OverlayTarget,
    manifest: Path | None,
    config: ResolvedOverlayConfig,
    services: CliServices,
    policy: ProtocolPolicy,
    *,
    run_canaries: bool,
) -> EvalResult[PreflightStatus]:
    provenance = config.provenance
    path = protocol_path(target, manifest)
    if manifest is None and not path.exists():
        if run_canaries or policy.arm_overrides:
            return Error(invalid("preflight_requires_manifest"))
        return Ok(PreflightStatus(overlay_provenance=provenance))
    service = services.preflight
    if run_canaries and service is None:
        return Error(unavailable("preflight-canaries"))
    return load_draft(path).bind(
        lambda draft: resolve_draft(draft, config, services, policy).bind(
            lambda protocol: (
                service.check(protocol, target, run_canaries=run_canaries)
                if service is not None
                else Ok(None)
            ).map(
                lambda _: PreflightStatus(
                    campaign_id=protocol.campaign_id,
                    credentials_checked=service is not None,
                    overlay_provenance=provenance,
                )
            )
        )
    )


def load_draft(path: Path) -> EvalResult[DraftProtocol]:
    draft = load_model(path, DraftProtocol)
    if isinstance(draft, Ok):
        return draft
    return load_model(path, FrozenManifest).bind(verify_manifest).bind(_as_draft)


def _freeze(
    target: OverlayTarget,
    manifest: Path | None,
    policy: ProtocolPolicy,
    services: CliServices,
) -> EvalResult[FrozenManifest]:
    return load_overlays(target, services).bind(
        lambda config: (
            load_model(protocol_path(target, manifest), DraftProtocol)
            .bind(lambda draft: resolve_draft(draft, config, services, policy))
            .bind(
                lambda resolved: protocol_digest(resolved).bind(
                    lambda digest: resolved.freeze(digest, services.utc_now().isoformat())
                )
            )
        )
    )


def freeze(
    ctx: typer.Context,
    manifest: ManifestOption = None,
    out: Annotated[Path | None, typer.Option("--out")] = None,
    allow_api_keys: bool = False,
    allow_live_mcp: bool = False,
    allow_host_pin: bool = False,
    subscription_only: bool = False,
    arm_override: OverridesOption = None,
    repo_root: RepoRoot = None,
    config_dir: ConfigDir = None,
) -> None:
    """Resolve and hash a draft protocol."""
    runtime = get_runtime_context(ctx)
    policy = ProtocolPolicy(
        allow_api_keys=allow_api_keys,
        allow_live_mcp=allow_live_mcp,
        allow_host_pin=allow_host_pin,
        subscription_only=subscription_only,
        arm_overrides=tuple(arm_override or ()),
    )
    target = target_for(runtime, repo_root, config_dir)
    frozen = _freeze(target, manifest, policy, runtime.services).bind(
        lambda f: persist_model(f, out)
    )
    scope: MutationScope = "frozen_manifest" if out is not None and frozen.is_ok() else "none"
    complete(runtime, "freeze", frozen.map(FreezeReceipt.from_manifest), mutations=scope)


def run(
    ctx: typer.Context,
    campaign_dir: CampaignDir,
    manifest: Annotated[Path | None, typer.Option("--manifest", "--frozen", "--protocol")] = None,
    allow_api_keys: bool = False,
    allow_env_only_billing: bool = False,
    allow_live_mcp: bool = False,
    allow_host_pin: bool = False,
    subscription_only: bool = False,
    snapshot_workspaces: bool = False,
    keep_workspaces: bool = False,
    base_dir: Annotated[Path | None, typer.Option("--base-dir")] = None,
    dry_run: bool = False,
    max_block_replays: Annotated[int, typer.Option(min=0)] = 1,
    arm_override: OverridesOption = None,
) -> None:
    """Dispatch a verified campaign or print its deterministic schedule."""
    runtime = get_runtime_context(ctx)
    target = target_for(runtime, work_dir=base_dir)
    policy = ProtocolPolicy(
        allow_api_keys=allow_api_keys or (subscription_only and allow_env_only_billing),
        allow_live_mcp=allow_live_mcp,
        allow_host_pin=allow_host_pin,
        subscription_only=subscription_only,
        arm_overrides=tuple(arm_override or ()),
    )
    frozen = load_model(protocol_path(target, manifest), FrozenManifest)
    if isinstance(frozen, Error):
        frozen = _freeze(target, manifest, policy, runtime.services)
    elif arm_override:
        frozen = Error(invalid("cannot_override_frozen_manifest"))
    else:
        frozen = verify_manifest(frozen.ok).bind(
            lambda f: _as_draft(f).bind(
                lambda d: load_overlays(target, runtime.services).bind(
                    lambda config: resolve_draft(d, config, runtime.services, policy).map(
                        lambda _: f
                    )
                )
            )
        )
    if dry_run:
        complete(runtime, "run", frozen.bind(build_abba_schedule))
    service = runtime.services.campaign
    if service is None:
        complete(runtime, "run", frozen.bind(lambda _: Error(unavailable("campaign-runner"))))
    run_result = frozen.bind(
        lambda f: service.run(
            RunRequest(
                manifest=f,
                campaign_dir=campaign_dir,
                target=target,
                allow_env_only_billing=allow_env_only_billing,
                snapshot_workspaces=snapshot_workspaces,
                keep_workspaces=keep_workspaces,
                max_block_replays=max_block_replays,
            )
        )
    )
    scope: MutationScope = "campaign_artifacts" if run_result.is_ok() else "none"
    complete(runtime, "run", run_result, mutations=scope)


def register_campaign_commands(app: typer.Typer) -> None:
    for command in (freeze, run, analyze, status):
        _ = app.command()(command)


def create_campaign_app() -> typer.Typer:
    return standalone_app(register_campaign_commands)
