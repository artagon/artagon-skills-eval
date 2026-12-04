"""Lazy Typer proxy for `skillopt-runner` failing closed with exit 69 when missing."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, runtime_checkable

import typer
from expression import Error
from typer.core import TyperCommand

if TYPE_CHECKING:
    from typer._click import Context as _CommandContext

from artagon_eval_core.cli.app import emit_cli_result
from artagon_eval_core.domain.errors import AdapterUnavailableError, EvalResult
from artagon_eval_core.domain.primitives import static_redacted_literal
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_core.plugins.contracts import (
    EP_OPTIMIZERS,
    is_optimizer_adapter,
    load_adapter,
)
from artagon_eval_core.runtime.logging import configure_stderr_logger
from artagon_eval_core.runtime.redact import SecretVault

app = typer.Typer(
    name="skillopt-runner",
    help="Isolated subscription proxy for the optional artagon-eval-skillopt adapter.",
    add_completion=False,
)


class SkillOptStatusPayload(FrozenModel):
    adapter: str
    install_extra: str
    available: bool


class SkillOptRunPayload(FrozenModel):
    completed: bool = True


@runtime_checkable
class _SleepRunner(Protocol):
    def run_sleep(self, tokens: tuple[str, ...]) -> EvalResult[None]: ...


class _RawArgsCommand(TyperCommand):
    def parse_args(self, ctx: _CommandContext, args: list[str]) -> list[str]:
        raw_args = args.copy()
        remaining = super().parse_args(ctx, args)
        ctx.args = raw_args
        return remaining


@app.callback(invoke_without_command=True)
def _default_status(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is None:
        status()


@app.command()
def status() -> None:
    """Check whether the optional artagon-eval-skillopt adapter is installed."""
    vault = SecretVault()
    logger = configure_stderr_logger(vault)
    loaded = load_adapter(
        EP_OPTIMIZERS,
        "skillopt",
        install_extra="skillopt",
        protocol_guard=is_optimizer_adapter,
    ).map(
        lambda adapter: SkillOptStatusPayload(
            adapter=adapter.name,
            install_extra=adapter.install_extra,
            available=True,
        )
    )
    code = emit_cli_result("skillopt-status", loaded, logger=logger)
    raise typer.Exit(code=code)


@app.command(
    cls=_RawArgsCommand,
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
def dry_run(ctx: typer.Context) -> None:
    """Run the adapter's sleep-only dry run with the supplied arguments."""
    vault = SecretVault()
    logger = configure_stderr_logger(vault)

    def run(adapter: object) -> EvalResult[SkillOptRunPayload]:
        if not isinstance(adapter, _SleepRunner):
            return Error(
                AdapterUnavailableError(
                    reason_code="adapter_contract_mismatch",
                    message=static_redacted_literal("Adapter lacks dry-run capability"),
                    adapter_name="skillopt",
                    install_extra="skillopt",
                )
            )
        return adapter.run_sleep(tuple(ctx.args)).map(lambda _: SkillOptRunPayload())

    result = load_adapter(
        EP_OPTIMIZERS,
        "skillopt",
        install_extra="skillopt",
        protocol_guard=is_optimizer_adapter,
    ).bind(run)
    raise typer.Exit(code=emit_cli_result("skillopt-dry-run", result, logger=logger))


def main() -> None:
    app()


if __name__ == "__main__":
    main()
