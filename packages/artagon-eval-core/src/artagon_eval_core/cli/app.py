"""Root Typer CLI for `harness-eval` using ctx.obj injection (zero module globals)."""

from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal, NoReturn, TextIO

import structlog
import typer
from expression import Error, Ok

from artagon_eval_core import __version__
from artagon_eval_core.cli.cmd_auth import register_auth_commands
from artagon_eval_core.cli.cmd_campaign import register_campaign_commands
from artagon_eval_core.cli.cmd_ops import register_ops_commands
from artagon_eval_core.cli.cmd_trace import register_trace_commands
from artagon_eval_core.cli.services import (
    CliRuntimeContext,
    ConfigDir,
    RepoRoot,
    configure_runtime_context,
)
from artagon_eval_core.domain.errors import (
    ErrEnvelope,
    EvalResult,
    MutationScope,
    NormativeExitCode,
    OkEnvelope,
    map_error_to_exit_code,
)
from artagon_eval_core.domain.primitives import SafeId
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_core.plugins.contracts import (
    EP_BENCHMARKS,
    EP_OPTIMIZERS,
    EP_SINKS,
    list_installed_adapters,
)
from artagon_eval_core.ports.effects import SecretScrubberPort
from artagon_eval_core.runtime.logging import configure_stderr_logger, log_eval_error
from artagon_eval_core.runtime.redact import SecretVault


@dataclass(frozen=True, slots=True)
class AppContext:
    """Per-invocation CLI context stored on typer.Context.obj."""

    output_format: Literal["json", "text"]
    scrubber: SecretScrubberPort
    logger: structlog.typing.FilteringBoundLogger


class VersionPayload(FrozenModel):
    package: str = "artagon-eval-core"
    version: str = __version__


class AdapterCatalogPayload(FrozenModel):
    optimizers: tuple[str, ...]
    benchmarks: tuple[str, ...]
    sinks: tuple[str, ...]


def emit_cli_result[T: FrozenModel](
    command: SafeId,
    result: EvalResult[T],
    *,
    logger: structlog.typing.FilteringBoundLogger,
    output_format: Literal["json", "text"] = "json",
    stdout: TextIO | None = None,
    mutations: MutationScope = "none",
) -> int:
    """Emit canonical Envelope[T] on stdout and mandatory redacted structlog on stderr."""
    out = sys.stdout if stdout is None else stdout
    match result:
        case Ok(data):
            envelope = OkEnvelope(command=command, mutations=mutations, data=data)
            _ = out.write(envelope.model_dump_json(indent=2) + "\n")
            return int(NormativeExitCode.OK)
        case Error(err):
            log_eval_error(logger, command, err)
            if output_format == "json":
                err_env = ErrEnvelope.from_eval_error(command, err, mutations=mutations)
                _ = out.write(err_env.model_dump_json(indent=2) + "\n")
            return int(map_error_to_exit_code(err))


def complete_cli[T: FrozenModel](
    runtime: CliRuntimeContext,
    command: SafeId,
    result: EvalResult[T],
    mutations: MutationScope,
) -> NoReturn:
    """Emit `result` with the mutation scope that the command really had, then exit."""
    code = emit_cli_result(
        command,
        result,
        logger=runtime.app.logger,
        output_format=runtime.app.output_format,
        mutations=mutations,
    )
    raise typer.Exit(code)


app = typer.Typer(
    name="harness-eval",
    help="Multi-CLI harness evaluation platform (functional core + lazy Pluggy adapters).",
    add_completion=False,
    no_args_is_help=True,
)


def _read_ctx_obj(
    ctx: typer.Context,
    _read_attr: Callable[[object, str], object] = getattr,
) -> object:
    return _read_attr(ctx, "obj")


def _get_ctx(ctx: typer.Context) -> AppContext:
    raw_obj = _read_ctx_obj(ctx)
    if isinstance(raw_obj, CliRuntimeContext):
        return raw_obj.app
    if isinstance(raw_obj, AppContext):
        return raw_obj
    vault = SecretVault()
    return AppContext(
        output_format="json",
        scrubber=vault,
        logger=configure_stderr_logger(vault),
    )


@app.callback()
def _init_context(
    ctx: typer.Context,
    output: Annotated[
        Literal["json", "text"],
        typer.Option("--output", help="Output format for command envelopes."),
    ] = "json",
    repo_root: RepoRoot = None,
    config_dir: ConfigDir = None,
    skills_dir: Annotated[
        Path | None, typer.Option("--skills-dir", help="Target skills directory override.")
    ] = None,
    work_dir: Annotated[
        Path | None, typer.Option("--work-dir", help="Isolated trial work directory.")
    ] = None,
    cli_overlay: Annotated[
        Path | None, typer.Option("--cli-overlay", help="JSON overlay file for CLI overrides.")
    ] = None,
    operator_cache: Annotated[
        Path | None,
        typer.Option("--operator-cache", help="Read-only JSON overlay for operator cache."),
    ] = None,
) -> None:
    if isinstance(_read_ctx_obj(ctx), CliRuntimeContext):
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
        return
    # Deferred: `--help` and a parse error must not pay for the shell, store, and plugin graph.
    from artagon_eval_core.cli.wiring import build_live_services

    vault = SecretVault()
    ctx.obj = AppContext(
        output_format=output,
        scrubber=vault,
        logger=configure_stderr_logger(vault),
    )
    configure_runtime_context(
        ctx,
        repo_root=repo_root,
        config_dir=config_dir,
        skills_dir=skills_dir,
        work_dir=work_dir,
        cli_overlay=cli_overlay,
        operator_cache=operator_cache,
        services=build_live_services(scrubber=vault),
    )


@app.command()
def version(ctx: typer.Context) -> None:
    """Print the installed artagon-eval-core version envelope."""
    app_ctx = _get_ctx(ctx)
    code = emit_cli_result(
        "version",
        Ok(VersionPayload()),
        logger=app_ctx.logger,
        output_format=app_ctx.output_format,
    )
    raise typer.Exit(code=code)


@app.command()
def adapters(ctx: typer.Context) -> None:
    """List lazily discovered Pluggy adapters without importing them."""
    app_ctx = _get_ctx(ctx)
    payload = AdapterCatalogPayload(
        optimizers=list_installed_adapters(EP_OPTIMIZERS),
        benchmarks=list_installed_adapters(EP_BENCHMARKS),
        sinks=list_installed_adapters(EP_SINKS),
    )
    code = emit_cli_result(
        "adapters",
        Ok(payload),
        logger=app_ctx.logger,
        output_format=app_ctx.output_format,
    )
    raise typer.Exit(code=code)


register_auth_commands(app)
register_campaign_commands(app)
register_trace_commands(app)
register_ops_commands(app)


def main() -> None:
    app()


if __name__ == "__main__":
    main()
