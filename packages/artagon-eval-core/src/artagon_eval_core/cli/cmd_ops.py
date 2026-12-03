"""Operational CLI commands and lazy adapter routing."""

from __future__ import annotations

from importlib.resources import files
from pathlib import Path
from typing import Annotated

import typer
from expression import Error, Ok
from rpds import HashTrieMap

from artagon_eval_core.cli.cmd_trace import export_campaign
from artagon_eval_core.cli.overlays import write_private
from artagon_eval_core.cli.services import (
    CliRuntimeContext,
    TraceExportOptions,
    billing_check,
    complete,
    get_runtime_context,
    invalid,
    standalone_app,
    target_for,
    unavailable,
)
from artagon_eval_core.domain.types import FrozenModel, JsonValue, PersistentMap
from artagon_eval_core.packaging.selfcheck import run_offline_selfcheck


class SchemaDocument(FrozenModel):
    name: str
    contents: str


class SchemaExport(FrozenModel):
    schemas: tuple[SchemaDocument, ...]
    out_dir: str | None = None


class NixShellPlan(FrozenModel):
    argv: tuple[str, ...]


def _schema_documents(runtime: CliRuntimeContext) -> tuple[SchemaDocument, ...]:
    try:
        root = files("artagon_eval_core.data.schemas")
        documents = tuple(
            SchemaDocument(name=entry.name, contents=entry.read_text(encoding="utf-8"))
            for entry in sorted(root.iterdir(), key=lambda item: item.name)
            if entry.name.endswith(".schema.json") and entry.is_file()
        )
    except (OSError, ModuleNotFoundError, UnicodeError):
        complete(runtime, "schema-export", Error(invalid("schema_read_failed")))
    if not documents:
        complete(runtime, "schema-export", Error(invalid("schema_read_failed")))
    return documents


def _write_schemas(
    runtime: CliRuntimeContext, out_dir: Path, docs: tuple[SchemaDocument, ...]
) -> None:
    for document in docs:
        result = write_private(out_dir / document.name, document.contents.encode("utf-8"))
        if isinstance(result, Error):
            complete(runtime, "schema-export", result)


def schema_export(
    ctx: typer.Context,
    out_dir: Annotated[Path | None, typer.Option("--out-dir", "--out")] = None,
) -> None:
    """Export packaged canonical schemas to an envelope or a directory."""
    runtime = get_runtime_context(ctx)
    documents = _schema_documents(runtime)
    if out_dir is not None:
        _write_schemas(runtime, out_dir, documents)
    complete(
        runtime,
        "schema-export",
        Ok(
            SchemaExport(
                schemas=documents if out_dir is None else (),
                out_dir=str(out_dir) if out_dir is not None else None,
            )
        ),
    )


def nix_check(
    ctx: typer.Context,
    repo_root: Annotated[Path | None, typer.Option("--repo-root")] = None,
    skip_nix_eval: Annotated[bool, typer.Option("--skip-nix-eval")] = False,
) -> None:
    """Run the offline workspace selfcheck."""
    del skip_nix_eval
    runtime = get_runtime_context(ctx)
    target = target_for(runtime, repo_root)
    complete(runtime, "nix-check", run_offline_selfcheck(target.repo_root.resolve()))


def nix_shell(
    ctx: typer.Context,
    repo_root: Annotated[Path | None, typer.Option("--repo-root")] = None,
) -> None:
    """Return an isolated Nix invocation without exposing environment values."""
    runtime = get_runtime_context(ctx)
    root = target_for(runtime, repo_root).repo_root.resolve()
    if not (root / "flake.nix").is_file():
        complete(runtime, "nix-shell", Error(invalid("flake_not_found")))
    complete(
        runtime,
        "nix-shell",
        Ok(
            NixShellPlan(
                argv=("nix", "develop", "--ignore-environment", str(root)),
            )
        ),
    )


def waza_import(
    ctx: typer.Context,
    eval_yaml: Annotated[Path | None, typer.Option("--eval")] = None,
    out: Annotated[Path | None, typer.Option("--out")] = None,
    materialize_dir: Annotated[str | None, typer.Option("--materialize-dir")] = None,
    trust_suite_code: Annotated[bool, typer.Option("--trust-suite-code")] = False,
    harnesses: Annotated[list[str] | None, typer.Option("--harnesses", "--harness")] = None,
    judge_harness: Annotated[str | None, typer.Option("--judge-harness")] = None,
    judge_panel: Annotated[list[str] | None, typer.Option("--judge-panel")] = None,
    subscription_only: Annotated[bool, typer.Option("--subscription-only")] = False,
) -> None:
    """Import a Waza suite using the configured adapter service."""
    runtime = get_runtime_context(ctx)
    found = runtime.services.registry.get_benchmark("waza")
    if isinstance(found, Error):
        complete(runtime, "waza-import", found)
    guard = billing_check(
        runtime.services,
        subscription_only=subscription_only,
        allow_api_keys=False,
        subscription=True,
    )
    if isinstance(guard, Error):
        complete(runtime, "waza-import", guard)
    if eval_yaml is None or out is None:
        complete(runtime, "waza-import", Error(invalid("missing_input")))
    service = runtime.services.adapter_commands
    if service is None:
        complete(runtime, "waza-import", Error(unavailable("waza")))
    options: PersistentMap[str, JsonValue] = HashTrieMap(
        {
            "materialize_dir": materialize_dir,
            "trust_suite_code": trust_suite_code,
            "harnesses": tuple(harnesses or ()),
            "judge_harness": judge_harness,
            "judge_panel": tuple(judge_panel or ()),
            "subscription_only": subscription_only,
        }
    )
    complete(runtime, "waza-import", service.waza_import(runtime.target, eval_yaml, out, options))


def waza_export(
    ctx: typer.Context,
    campaign_dir: Annotated[Path | None, typer.Option("--campaign-dir", "--campaign")] = None,
    out: Annotated[Path | None, typer.Option("--out")] = None,
    arm: Annotated[str | None, typer.Option("--arm")] = None,
    require_workspaces: Annotated[bool, typer.Option("--require-workspaces")] = False,
    allow_unsplit_v1: Annotated[bool, typer.Option("--allow-unsplit-v1")] = False,
    hash_holdout_payloads: Annotated[bool, typer.Option("--hash-holdout-payloads")] = False,
    hmac_key_file: Annotated[Path | None, typer.Option("--hmac-key-file")] = None,
) -> None:
    """Export traces through the policy-enforcing trace service."""
    runtime = get_runtime_context(ctx)
    found = runtime.services.registry.get_sink("waza-outcome")
    if isinstance(found, Error):
        complete(runtime, "waza-export", found)
    if campaign_dir is None or out is None:
        complete(runtime, "waza-export", Error(invalid("missing_input")))
    options = TraceExportOptions(
        campaign_dir=campaign_dir,
        export_format="waza-outcome",
        out=out,
        arm=arm,
        require_workspaces=require_workspaces,
        allow_unsplit_v1=allow_unsplit_v1,
        hash_holdout_payloads=hash_holdout_payloads,
        hmac_key_file=hmac_key_file,
        repo_root=runtime.target.repo_root,
    )
    complete(runtime, "waza-export", export_campaign(runtime, options))


def _check_optimizer(
    runtime: CliRuntimeContext,
    engine: str,
    subscription_only: bool,
    allow_api_keys: bool,
    allow_no_holdout: bool,
    surface: str | None,
) -> None:
    if engine not in ("optimize-anything", "dspy-gepa"):
        complete(runtime, "optimize-gepa", Error(invalid("invalid_engine")))
    found = runtime.services.registry.get_optimizer(engine)
    if isinstance(found, Error):
        complete(runtime, "optimize-gepa", found)
    guard = billing_check(
        runtime.services,
        subscription_only=subscription_only,
        allow_api_keys=allow_api_keys,
        subscription=True,
    )
    if isinstance(guard, Error):
        complete(runtime, "optimize-gepa", guard)
    if allow_api_keys or allow_no_holdout or surface not in (None, "skill_eval"):
        complete(runtime, "optimize-gepa", Error(invalid("unsafe_optimizer_options")))


def optimize_gepa(
    ctx: typer.Context,
    skill_root: Annotated[Path | None, typer.Option("--skill-root")] = None,
    out_dir: Annotated[Path | None, typer.Option("--out-dir")] = None,
    tasks_file: Annotated[Path | None, typer.Option("--tasks-file")] = None,
    engine: Annotated[str, typer.Option("--engine")] = "optimize-anything",
    harness: Annotated[str, typer.Option("--harness")] = "claude",
    model: Annotated[str | None, typer.Option("--model")] = None,
    effort: Annotated[str | None, typer.Option("--effort")] = None,
    surface: Annotated[str | None, typer.Option("--surface")] = None,
    max_cli_launches: Annotated[int, typer.Option("--max-cli-launches")] = 20,
    max_concurrency: Annotated[int, typer.Option("--max-concurrency")] = 2,
    max_metric_calls: Annotated[int, typer.Option("--max-metric-calls")] = 12,
    num_threads: Annotated[int, typer.Option("--num-threads")] = 4,
    seed: Annotated[int, typer.Option("--seed")] = 0,
    max_ai_credits: Annotated[int | None, typer.Option("--max-ai-credits")] = None,
    hmac_key_file: Annotated[Path | None, typer.Option("--hmac-key-file")] = None,
    allow_unsandboxed_candidates: Annotated[
        bool, typer.Option("--allow-unsandboxed-candidates")
    ] = False,
    allow_no_holdout: Annotated[bool, typer.Option("--allow-no-holdout")] = False,
    allow_api_keys: Annotated[bool, typer.Option("--allow-api-keys")] = False,
    subscription_only: Annotated[bool, typer.Option("--subscription-only")] = False,
) -> None:
    """Route optimization to an installed adapter with subscription guards."""
    runtime = get_runtime_context(ctx)
    _check_optimizer(runtime, engine, subscription_only, allow_api_keys, allow_no_holdout, surface)
    if skill_root is None or out_dir is None:
        complete(runtime, "optimize-gepa", Error(invalid("missing_input")))
    service = runtime.services.adapter_commands
    if service is None:
        complete(runtime, "optimize-gepa", Error(unavailable("dspy")))
    options: PersistentMap[str, JsonValue] = HashTrieMap(
        {
            "skill_root": str(skill_root),
            "out_dir": str(out_dir),
            "tasks_file": str(tasks_file) if tasks_file is not None else None,
            "engine": engine,
            "harness": harness,
            "model": model,
            "effort": effort,
            "surface": "skill_eval",
            "max_cli_launches": max_cli_launches,
            "max_concurrency": max_concurrency,
            "max_metric_calls": max_metric_calls,
            "num_threads": num_threads,
            "seed": seed,
            "max_ai_credits": max_ai_credits,
            "hmac_key_file": str(hmac_key_file) if hmac_key_file is not None else None,
            "allow_unsandboxed_candidates": allow_unsandboxed_candidates,
            "subscription_only": subscription_only,
        }
    )
    complete(runtime, "optimize-gepa", service.optimize_gepa(runtime.target, options))


def register_ops_commands(app: typer.Typer) -> None:
    """Register the operational command surface on an application."""
    schema = typer.Typer(add_completion=False, no_args_is_help=True)
    _ = schema.command("export")(schema_export)
    app.add_typer(schema, name="schema")
    _ = app.command("nix-check")(nix_check)
    _ = app.command("nix-shell")(nix_shell)
    _ = app.command("waza-import")(waza_import)
    _ = app.command("waza-export")(waza_export)
    _ = app.command("optimize-gepa")(optimize_gepa)


def create_ops_app() -> typer.Typer:
    """Create an independently invocable operations app."""
    return standalone_app(register_ops_commands)
