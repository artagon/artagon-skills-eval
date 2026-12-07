"""Dependency injection and typed boundary contracts for the harness CLI."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal, Never, Protocol

import typer
import yaml
from expression import Error, Ok

from artagon_eval_core.cli.overlays import (
    OverlayTarget,
    ResolvedOverlayConfig,
    read_overlay_layer,
    resolve_overlay_config,
)
from artagon_eval_core.domain.billing import enforce_subscription_no_metered_env
from artagon_eval_core.domain.errors import (
    AdapterUnavailableError,
    BillingGuardError,
    EvalResult,
    MutationScope,
    SchemaUsageError,
)
from artagon_eval_core.domain.primitives import SafeId, static_redacted_literal
from artagon_eval_core.domain.protocol import FrozenManifest, ResolvedProtocol
from artagon_eval_core.domain.stats_inference import TrialScoreSample
from artagon_eval_core.domain.types import FrozenModel, JsonValue, PersistentMap
from artagon_eval_core.plugins.contracts import TelemetryExportReceipt
from artagon_eval_core.plugins.registry import PluginRegistry
from artagon_eval_core.ports.effects import (
    ClockPort,
    KeyringPort,
    SqlQueryResult,
    SubprocessPort,
)

if TYPE_CHECKING:
    from artagon_eval_core.cli.app import AppContext

RepoRoot = Annotated[Path | None, typer.Option("--repo-root")]
ConfigDir = Annotated[Path | None, typer.Option("--config-dir")]
CampaignDir = Annotated[Path, typer.Option("--campaign-dir", "--campaign")]


class CampaignStatus(FrozenModel):
    campaign_id: str
    planned_trials: int
    recorded_traces: int | None


class RunRequest(FrozenModel):
    manifest: FrozenManifest
    campaign_dir: Path
    target: OverlayTarget
    allow_env_only_billing: bool = False
    snapshot_workspaces: bool = False
    keep_workspaces: bool = False
    max_block_replays: int = 1


class CampaignService(Protocol):
    def run(self, request: RunRequest) -> EvalResult[CampaignStatus]: ...

    def status(self, campaign_dir: Path) -> EvalResult[CampaignStatus]: ...

    def analyze_samples(
        self, campaign_dir: Path, manifest: FrozenManifest
    ) -> EvalResult[tuple[TrialScoreSample, ...]]: ...


class PreflightService(Protocol):
    def check(
        self, protocol: ResolvedProtocol, target: OverlayTarget, *, run_canaries: bool
    ) -> EvalResult[None]: ...


class TraceExportOptions(FrozenModel):
    campaign_dir: Path
    export_format: str
    out: Path | None = None
    endpoint: str | None = None
    arm: str | None = None
    require_workspaces: bool = False
    mlflow_experiment_id: str | None = None
    project_name: str = "artagon-harness-eval"
    allow_unsplit_v1: bool = False
    hash_holdout_payloads: bool = False
    hmac_key_file: Path | None = None
    allow_remote_export: bool = False
    repo_root: Path | None = None


class TraceService(Protocol):
    def query_readonly_sql(self, campaign_dir: Path, sql: str) -> EvalResult[SqlQueryResult]: ...

    def contains_holdout(self, campaign_dir: Path) -> EvalResult[bool]: ...

    def export_traces(self, options: TraceExportOptions) -> EvalResult[TelemetryExportReceipt]:
        """Enforce split, endpoint, and custody policies before writing payloads."""
        ...


class AdapterCommands(Protocol):
    def waza_import(
        self, target: OverlayTarget, source: Path, out: Path, options: PersistentMap[str, JsonValue]
    ) -> EvalResult[FrozenModel]: ...

    def optimize_gepa(
        self, target: OverlayTarget, options: PersistentMap[str, JsonValue]
    ) -> EvalResult[FrozenModel]: ...


@dataclass(frozen=True, slots=True)
class CliServices:
    campaign: CampaignService | None = None
    trace: TraceService | None = None
    preflight: PreflightService | None = None
    keyring: KeyringPort | None = None
    subprocess: SubprocessPort | None = None
    clock: ClockPort | None = None
    registry: PluginRegistry = field(default_factory=PluginRegistry)
    adapter_commands: AdapterCommands | None = None
    environment: Mapping[str, str] | None = None
    cli_overrides: Mapping[str, JsonValue] | Path | None = None
    operator_cache: Mapping[str, JsonValue] | Path | None = None

    def env(self) -> Mapping[str, str]:
        return os.environ if self.environment is None else self.environment

    def utc_now(self) -> datetime:
        return datetime.now(UTC) if self.clock is None else self.clock.utc_now()


@dataclass(frozen=True, slots=True)
class CliRuntimeContext:
    app: AppContext
    target: OverlayTarget
    services: CliServices = CliServices()


def get_runtime_context(
    ctx: typer.Context,
    _read_attr: Callable[[object, str], object] = getattr,
) -> CliRuntimeContext:
    from artagon_eval_core.cli.app import AppContext
    from artagon_eval_core.runtime.logging import configure_stderr_logger
    from artagon_eval_core.runtime.redact import SecretVault

    raw = _read_attr(ctx, "obj")
    if isinstance(raw, CliRuntimeContext):
        return raw
    if not isinstance(raw, AppContext):
        vault = SecretVault()
        raw = AppContext("json", vault, configure_stderr_logger(vault))
    return CliRuntimeContext(raw, OverlayTarget(repo_root=Path.cwd()))


def configure_runtime_context(
    ctx: typer.Context,
    *,
    output: Literal["json", "text"] | None = None,
    repo_root: Path | None = None,
    config_dir: Path | None = None,
    skills_dir: Path | None = None,
    work_dir: Path | None = None,
    services: CliServices | None = None,
    cli_overlay: Path | None = None,
    operator_cache: Path | None = None,
) -> None:
    runtime = get_runtime_context(ctx)
    selected = runtime.services if services is None else services
    ctx.obj = CliRuntimeContext(
        app=runtime.app if output is None else replace(runtime.app, output_format=output),
        target=target_for(runtime, repo_root, config_dir, skills_dir=skills_dir, work_dir=work_dir),
        services=replace(
            selected,
            cli_overrides=cli_overlay or selected.cli_overrides,
            operator_cache=operator_cache or selected.operator_cache,
        ),
    )


def target_for(
    runtime: CliRuntimeContext,
    repo_root: Path | None = None,
    config_dir: Path | None = None,
    *,
    skills_dir: Path | None = None,
    work_dir: Path | None = None,
) -> OverlayTarget:
    old = runtime.target
    return OverlayTarget(
        repo_root=repo_root or old.repo_root,
        config_dir=config_dir or old.config_dir,
        skills_dir=skills_dir or old.skills_dir,
        work_dir=work_dir or old.work_dir,
    )


def standalone_app(register: Callable[[typer.Typer], None]) -> typer.Typer:
    app = typer.Typer(add_completion=False, no_args_is_help=True)

    @app.callback()
    def _init(
        ctx: typer.Context,
        output: Annotated[Literal["json", "text"] | None, typer.Option("--output")] = None,
        repo_root: RepoRoot = None,
        config_dir: ConfigDir = None,
        skills_dir: Annotated[Path | None, typer.Option("--skills-dir")] = None,
        work_dir: Annotated[Path | None, typer.Option("--work-dir")] = None,
        cli_overlay: Annotated[Path | None, typer.Option("--cli-overlay")] = None,
        operator_cache: Annotated[Path | None, typer.Option("--operator-cache")] = None,
    ) -> None:
        configure_runtime_context(
            ctx,
            output=output,
            repo_root=repo_root,
            config_dir=config_dir,
            skills_dir=skills_dir,
            work_dir=work_dir,
            cli_overlay=cli_overlay,
            operator_cache=operator_cache,
        )

    register(app)
    return app


def complete[T: FrozenModel](
    runtime: CliRuntimeContext,
    command: SafeId,
    result: EvalResult[T],
    *,
    mutations: MutationScope = "none",
) -> Never:
    from artagon_eval_core.cli.app import emit_cli_result

    raise typer.Exit(
        emit_cli_result(
            command,
            result,
            logger=runtime.app.logger,
            output_format=runtime.app.output_format,
            mutations=mutations,
        )
    )


def invalid(reason: str) -> SchemaUsageError:
    return SchemaUsageError(
        reason_code=reason,
        message=static_redacted_literal("Invalid or unavailable command input"),
    )


def unavailable(name: str, install_extra: str | None = None) -> AdapterUnavailableError:
    return AdapterUnavailableError(
        reason_code="service_unavailable",
        message=static_redacted_literal("The requested runtime service is unavailable"),
        adapter_name=name,
        install_extra=install_extra or name,
    )


def billing_check(
    services: CliServices, *, subscription_only: bool, allow_api_keys: bool, subscription: bool
) -> EvalResult[None]:
    if subscription_only and allow_api_keys:
        return Error(
            BillingGuardError(
                reason_code="conflicting_billing_flags",
                message=static_redacted_literal("Subscription-only mode forbids API-key execution"),
            )
        )
    return enforce_subscription_no_metered_env(services.env()) if subscription else Ok(None)


def load_overlays(
    target: OverlayTarget, services: CliServices
) -> EvalResult[ResolvedOverlayConfig]:
    try:
        return Ok(
            resolve_overlay_config(
                target,
                cli_overrides=read_overlay_layer(services.cli_overrides),
                operator_cache=read_overlay_layer(services.operator_cache),
            )
        )
    except (OSError, ValueError, TypeError, RecursionError, yaml.YAMLError):
        return Error(invalid("invalid_config_overlay"))
