"""CLI entrypoint for `harness-eval-nix-check` (starter Phase 0/1 verification)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from artagon_eval_core.cli.app import emit_cli_result
from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.packaging.selfcheck import (
    NixReceiptSummary as NixReceiptSummary,
    inspect_locked_receipt as inspect_locked_receipt,
    run_offline_selfcheck,
)
from artagon_eval_core.runtime.logging import configure_stderr_logger
from artagon_eval_core.runtime.redact import SecretVault

app = typer.Typer(
    name="harness-eval-nix-check",
    help="Verify locked Nix versions and ADR-0006 offline flake readiness.",
    no_args_is_help=False,
)


def _inspect_locked_receipt(repo_root: Path) -> EvalResult[NixReceiptSummary]:
    return inspect_locked_receipt(repo_root)


def _run_check(repo_root: Path, *, offline: bool) -> None:
    vault = SecretVault()
    logger = configure_stderr_logger(vault)
    root = repo_root.resolve()
    if offline:
        code = emit_cli_result("nix-check", run_offline_selfcheck(root), logger=logger)
    else:
        code = emit_cli_result("nix-check", _inspect_locked_receipt(root), logger=logger)
    raise typer.Exit(code=code)


@app.callback(invoke_without_command=True)
def root(
    ctx: typer.Context,
    repo_root: Annotated[
        Path,
        typer.Option("--repo-root", help="Workspace root containing flake.nix and nix/."),
    ] = Path(),
    offline: Annotated[bool, typer.Option("--offline", help="Run the offline selfcheck.")] = False,
) -> None:
    """Validate the lock receipt and optionally the offline workspace."""
    if ctx.invoked_subcommand is None:
        _run_check(repo_root, offline=offline)
    if repo_root != Path() or offline:
        message = "Place options after the check command when using a subcommand"
        raise typer.BadParameter(message)


@app.command()
def check(
    repo_root: Annotated[Path | None, typer.Option("--repo-root")] = None,
    offline: Annotated[bool, typer.Option("--offline")] = False,
) -> None:
    """Validate the receipt, with optional offline selfcheck."""
    _run_check(repo_root or Path(), offline=offline)


def main() -> None:
    app()


if __name__ == "__main__":
    app()
