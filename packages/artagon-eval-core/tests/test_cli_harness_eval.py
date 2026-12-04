"""CLI and bootstrap compatibility contracts for harness-eval."""

from __future__ import annotations

import ast
import json
import re
from dataclasses import replace
from pathlib import Path

import pytest
from expression import Error, Ok
from rpds import HashTrieMap
from typer.testing import CliRunner

from artagon_eval_core.cli.app import AppContext
from artagon_eval_core.cli.cmd_auth import create_auth_app
from artagon_eval_core.cli.cmd_campaign import create_campaign_app
from artagon_eval_core.cli.cmd_ops import create_ops_app
from artagon_eval_core.cli.cmd_trace import create_trace_app
from artagon_eval_core.cli.overlays import OverlayTarget, resolve_overlay_config
from artagon_eval_core.cli.services import (
    CampaignStatus,
    CliRuntimeContext,
    CliServices,
    RunRequest,
    TraceExportOptions,
    load_overlays,
    unavailable,
)
from artagon_eval_core.domain.auth import CampaignBudget, SubscriptionAuth
from artagon_eval_core.domain.billing import (
    METERED_BILLING_ENV_PREFIXES,
    METERED_BILLING_ENV_VARS,
)
from artagon_eval_core.domain.primitives import static_redacted_literal
from artagon_eval_core.domain.protocol import ArmSpec, DraftProtocol, ProtocolTaskSpec
from artagon_eval_core.domain.stats_inference import TrialScoreSample
from artagon_eval_core.plugins.contracts import TelemetryExportReceipt
from artagon_eval_core.plugins.registry import PluginRegistry
from artagon_eval_core.ports.effects import SqlQueryResult
from artagon_eval_core.runtime.logging import configure_stderr_logger
from artagon_eval_core.runtime.redact import SecretVault

_ROOT = Path(__file__).resolve().parents[3]


def _launcher_constants(path: Path) -> dict[str, tuple[str, ...]]:
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path), feature_version=(3, 9))
    constants: dict[str, tuple[str, ...]] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if isinstance(target, ast.Name) and target.id in {
                "METERED_BILLING_ENV_VARS",
                "METERED_BILLING_ENV_PREFIXES",
            }:
                value = ast.literal_eval(node.value)
                assert isinstance(value, tuple)
                assert all(isinstance(item, str) for item in value)
                constants[target.id] = value
    return constants


@pytest.mark.parametrize("name", ["harness-eval.py", "harness-eval-nix-check.py"])
def test_launchers_parse_as_python39_and_match_billing_constants(name: str) -> None:
    constants = _launcher_constants(_ROOT / "scripts" / name)
    assert constants == {
        "METERED_BILLING_ENV_VARS": METERED_BILLING_ENV_VARS,
        "METERED_BILLING_ENV_PREFIXES": METERED_BILLING_ENV_PREFIXES,
    }


def test_nix_billing_names_match_domain() -> None:
    flake = (_ROOT / "flake.nix").read_text(encoding="utf-8")
    match = re.search(r"\bmeteredEnvVars\s*=\s*\[(.*?)\];", flake, re.DOTALL)
    assert match is not None
    nix_names = re.findall(r'"([A-Z][A-Z0-9_]*)"', match.group(1))
    assert len(nix_names) == len(set(nix_names))
    assert set(nix_names) == set(METERED_BILLING_ENV_VARS)


def test_external_repo_without_configs_uses_packaged_defaults(tmp_path: Path) -> None:
    result = load_overlays(OverlayTarget(repo_root=tmp_path), CliServices(environment={}))
    assert isinstance(result, Ok)
    assert result.ok.provenance["providers.json"] == "packaged"


def test_overlay_precedence_keeps_operator_cache_last(tmp_path: Path) -> None:
    config_dir = tmp_path / "configs"
    config_dir.mkdir()
    (config_dir / "custom.json").write_text('{"layer":"target"}', encoding="utf-8")
    services = CliServices(
        environment={},
        cli_overrides=HashTrieMap({"custom.json": HashTrieMap({"layer": "cli"})}),
        operator_cache=HashTrieMap({"custom.json": HashTrieMap({"layer": "operator"})}),
    )
    result = resolve_overlay_config(
        OverlayTarget(repo_root=tmp_path),
        cli_overrides=services.cli_overrides,
        operator_cache=services.operator_cache,
    )
    assert result.values["custom.json"] == HashTrieMap({"layer": "operator"})
    assert result.provenance["custom.json"] == "operator_cache"


def _runtime(root: Path, env: dict[str, str] | None = None) -> CliRuntimeContext:
    vault = SecretVault()
    app = AppContext("json", vault, configure_stderr_logger(vault))
    return CliRuntimeContext(app, OverlayTarget(repo_root=root), CliServices(environment=env or {}))


def _write_draft(path: Path) -> None:
    draft = DraftProtocol.model_validate(
        {
            "campaign_id": "camp-1",
            "seed": 7,
            "budget": CampaignBudget(max_wall_seconds=60),
            "tasks": (ProtocolTaskSpec(task_id="task-1", prompt="do work"),),
            "arms": (
                ArmSpec.model_validate(
                    {
                        "arm_id": "a",
                        "harness": "claude",
                        "auth": SubscriptionAuth(),
                        "model": "model-a",
                    }
                ),
                ArmSpec.model_validate(
                    {
                        "arm_id": "b",
                        "harness": "codex",
                        "auth": SubscriptionAuth(),
                        "model": "model-b",
                    }
                ),
            ),
        }
    )
    path.write_text(draft.model_dump_json(), encoding="utf-8")


def test_freeze_writes_verified_manifest_and_detects_tampering(tmp_path: Path) -> None:
    _write_draft(tmp_path / "protocol.json")
    frozen_path = tmp_path / "manifest.frozen.json"
    runner = CliRunner()
    app = create_campaign_app()
    result = runner.invoke(
        app,
        ["freeze", "--protocol", "protocol.json", "--out", str(frozen_path)],
        obj=_runtime(tmp_path),
    )
    if result.exception is not None:
        raise result.exception
    assert result.exit_code == 0, result.output
    envelope = json.loads(result.stdout)
    frozen = json.loads(frozen_path.read_text(encoding="utf-8"))
    assert envelope["data"]["manifest_sha256"] == frozen["manifest_sha256"]
    frozen["seed"] += 1
    frozen_path.write_text(json.dumps(frozen), encoding="utf-8")
    status = runner.invoke(app, ["status", "--campaign-dir", str(tmp_path)], obj=_runtime(tmp_path))
    assert status.exit_code == 5
    assert json.loads(status.stdout)["reason_code"] == "manifest_sha256_mismatch"


def test_freeze_rejects_metered_environment_without_exposing_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_draft(tmp_path / "protocol.json")
    secret = "fake-" + "secret-value-for-cli-test"
    monkeypatch.setenv("OPENAI_API_KEY", secret)
    result = CliRunner().invoke(
        create_campaign_app(),
        ["--repo-root", str(tmp_path), "freeze", "--manifest", "protocol.json"],
    )
    assert result.exit_code == 4
    assert json.loads(result.stdout)["ok"] is False
    assert json.loads(result.stderr)["reason_code"] == "subscription_forbids_metered_env"
    assert secret not in result.stdout
    assert secret not in result.stderr


class _CampaignFake:
    def __init__(self) -> None:
        self.request: RunRequest | None = None

    def run(self, request: RunRequest) -> Ok[CampaignStatus]:
        self.request = request
        return self.status(request.campaign_dir)

    def status(self, _campaign_dir: Path) -> Ok[CampaignStatus]:
        return Ok(CampaignStatus(campaign_id="camp-1", planned_trials=2, recorded_traces=2))

    def analyze_samples(
        self, _campaign_dir: Path, _manifest: object
    ) -> Ok[tuple[TrialScoreSample, ...]]:
        return Ok(())


def test_campaign_run_dispatches_verified_manifest(tmp_path: Path) -> None:
    _write_draft(tmp_path / "protocol.json")
    fake = _CampaignFake()
    runtime = replace(_runtime(tmp_path), services=CliServices(environment={}, campaign=fake))
    result = CliRunner().invoke(
        create_campaign_app(),
        ["run", "--campaign", str(tmp_path), "--max-block-replays", "0"],
        obj=runtime,
    )
    assert result.exit_code == 0, result.output
    assert fake.request is not None
    assert fake.request.campaign_dir == tmp_path
    assert fake.request.max_block_replays == 0
    assert len(fake.request.manifest.manifest_sha256) == 64


def test_analyze_emits_itt_and_holm_summary(tmp_path: Path) -> None:
    _write_draft(tmp_path / "protocol.json")
    runner = CliRunner()
    app = create_campaign_app()
    runtime = _runtime(tmp_path)
    frozen = runner.invoke(
        app, ["freeze", "--out", str(tmp_path / "manifest.frozen.json")], obj=runtime
    )
    assert frozen.exit_code == 0, frozen.output
    planned = runner.invoke(app, ["run", "--campaign", str(tmp_path), "--dry-run"], obj=runtime)
    assert planned.exit_code == 0, planned.output
    blocks = json.loads(planned.stdout)["data"]["blocks"]
    samples = [
        {
            "trial_id": slot["trial_id"],
            "block_id": slot["block_id"],
            "arm_id": slot["arm_id"],
            "status": "completed",
            "verified_success": True,
        }
        for block in blocks
        for slot in block["slots"]
        if slot["arm_id"] == "b"
    ]
    (tmp_path / "samples.json").write_text(json.dumps({"samples": samples}), encoding="utf-8")
    result = runner.invoke(app, ["analyze", "--campaign", str(tmp_path)], obj=runtime)
    assert result.exit_code == 0, result.output
    analysis = json.loads(result.stdout)["data"]
    assert analysis["comparisons"][0]["itt"]["mean_lift"] == 1.0
    assert analysis["comparisons"][0]["p_value_holm"] == 1.0
    assert json.loads((tmp_path / "summary.json").read_text(encoding="utf-8")) == analysis


def test_cli_uses_operator_cache_over_explicit_overlay(tmp_path: Path) -> None:
    cli = tmp_path / "cli.json"
    cache = tmp_path / "cache.json"
    cli.write_text('{"providers.json": {"selected": "cli"}}', encoding="utf-8")
    cache.write_text('{"providers.json": {"selected": "cache"}}', encoding="utf-8")
    result = CliRunner().invoke(
        create_auth_app(),
        ["--cli-overlay", str(cli), "--operator-cache", str(cache), "preflight"],
        obj=_runtime(tmp_path),
    )
    assert result.exit_code == 0, result.output
    assert (
        json.loads(result.stdout)["data"]["overlay_provenance"]["providers.json"]
        == "operator_cache"
    )


def test_preflight_external_repo_has_packaged_defaults(tmp_path: Path) -> None:
    result = CliRunner().invoke(
        create_auth_app(), ["preflight", "--repo-root", str(tmp_path)], obj=_runtime(tmp_path)
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)["data"]
    assert data["overlay_provenance"]["providers.json"] == "packaged"


def test_trace_export_requires_hash_and_backend(tmp_path: Path) -> None:
    runner = CliRunner()
    app = create_trace_app()
    args = ["trace-export", "--campaign-dir", str(tmp_path), "--format", "otlp-json"]
    blocked = runner.invoke(app, args, obj=_runtime(tmp_path))
    assert blocked.exit_code == 5
    assert json.loads(blocked.stdout)["ok"] is False
    missing = runner.invoke(app, [*args, "--hash-holdout-payloads"], obj=_runtime(tmp_path))
    assert missing.exit_code == 69
    assert json.loads(missing.stdout)["ok"] is False


def test_trace_query_requires_a_backend(tmp_path: Path) -> None:
    result = CliRunner().invoke(
        create_trace_app(),
        ["trace-query", "--campaign-dir", str(tmp_path), "--sql", "SELECT 1"],
        obj=_runtime(tmp_path),
    )
    assert result.exit_code == 69
    assert json.loads(result.stdout)["ok"] is False


class _TraceFake:
    def __init__(self, *, holdout: bool = True) -> None:
        self.queries: list[tuple[Path, str]] = []
        self.exports: list[TraceExportOptions] = []
        self.holdout = holdout

    def contains_holdout(self, _campaign_dir: Path) -> Ok[bool]:
        return Ok(self.holdout)

    def query_readonly_sql(self, campaign_dir: Path, sql: str) -> Ok[SqlQueryResult]:
        self.queries.append((campaign_dir, sql))
        return Ok(SqlQueryResult(backend="duckdb", columns=("count",), rows=((2,),)))

    def export_traces(self, options: TraceExportOptions) -> Ok[TelemetryExportReceipt]:
        self.exports.append(options)
        return Ok(
            TelemetryExportReceipt(
                sink_name="otlp-json",
                exported_trial_count=2,
                holdout_payloads_hashed=options.hash_holdout_payloads,
                destination=static_redacted_literal("local"),
            )
        )


def test_trace_commands_forward_sql_and_hash_flag(tmp_path: Path) -> None:
    fake = _TraceFake()
    runtime = _runtime(tmp_path)
    runtime = replace(runtime, services=replace(runtime.services, trace=fake))
    runner = CliRunner()
    app = create_trace_app()
    query = runner.invoke(
        app, ["trace-query", "--campaign-dir", str(tmp_path), "--sql", "SELECT 2"], obj=runtime
    )
    assert query.exit_code == 0, query.output
    assert fake.queries == [(tmp_path, "SELECT 2")]
    export = runner.invoke(
        app,
        [
            "trace-export",
            "--campaign-dir",
            str(tmp_path),
            "--format",
            "otlp-json",
            "--hash-holdout-payloads",
        ],
        obj=runtime,
    )
    assert export.exit_code == 0, export.output
    assert len(fake.exports) == 1
    assert fake.exports[0].campaign_dir == tmp_path
    assert fake.exports[0].hash_holdout_payloads is True


@pytest.mark.parametrize(("has_holdout", "exit_code"), [(True, 5), (False, 0)])
def test_unhashed_export_requires_non_holdout_proof(
    tmp_path: Path, has_holdout: bool, exit_code: int
) -> None:
    fake = _TraceFake(holdout=has_holdout)
    runtime = replace(_runtime(tmp_path), services=CliServices(trace=fake, environment={}))
    result = CliRunner().invoke(
        create_trace_app(),
        ["trace-export", "--campaign", str(tmp_path), "--format", "otlp-json"],
        obj=runtime,
    )
    assert result.exit_code == exit_code, result.output
    assert len(fake.exports) == int(not has_holdout)


def test_schema_export_contains_packaged_protocol(tmp_path: Path) -> None:
    result = CliRunner().invoke(create_ops_app(), ["schema", "export"], obj=_runtime(tmp_path))
    assert result.exit_code == 0, result.output
    documents = json.loads(result.stdout)["data"]["schemas"]
    assert any(item["name"] == "protocol.schema.json" for item in documents)


def test_nix_check_validates_the_workspace_receipt() -> None:
    result = CliRunner().invoke(create_ops_app(), ["nix-check", "--repo-root", str(_ROOT)])
    assert result.exit_code == 0, result.output
    receipt = json.loads(result.stdout)
    assert receipt["command"] == "nix-check"
    assert receipt["data"]["schema_count"] > 0
    assert receipt["data"]["boundary_violations"] == 0


@pytest.mark.parametrize(
    ("method", "args"),
    [
        ("get_benchmark", ["waza-import"]),
        ("get_sink", ["waza-export"]),
        ("get_optimizer", ["optimize-gepa"]),
    ],
)
def test_optional_adapter_absence_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str, args: list[str]
) -> None:
    def missing(_registry: PluginRegistry, name: str) -> Error:
        return Error(unavailable(name))

    monkeypatch.setattr(PluginRegistry, method, missing)
    result = CliRunner().invoke(create_ops_app(), args, obj=_runtime(tmp_path))
    assert result.exit_code == 69
    assert json.loads(result.stdout)["ok"] is False
