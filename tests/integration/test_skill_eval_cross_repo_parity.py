"""Exercise skill CLI targeting against an external multi-plugin fixture."""

from __future__ import annotations

import ast
import json
from pathlib import Path

from expression import Ok
from typer.testing import CliRunner

from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_core.ports.effects import SubprocessResult
from artagon_eval_core.ports.fakes import FakeHmacCustodyPort, FakeSubprocessPort
from artagon_eval_skills.cli.cmd_lint_ext import create_skill_lint_app
from artagon_eval_skills.cli.cmd_workflows import WorkflowHooks, create_skill_eval_app
from artagon_eval_skills.workflows.application import WorkflowServices


class _ExternalReceipt(FrozenModel):
    checked: int
    ok: bool = True


_EVAL_YAML = "version: 2\ntasks:\n  - tasks/smoke-01.yaml\n"


def _fixture(root: Path) -> dict[str, bytes]:
    for plugin, skill in (("alpha", "demo-skill"), ("beta", "other-skill")):
        target = root / "plugins" / plugin / "skills" / skill
        (target / "evals").mkdir(parents=True)
        _ = (target / "SKILL.md").write_text(
            f"---\nname: {skill}\ndescription: Evaluate {skill}.\n---\n\n# {skill}\n"
        )
        _ = (target / "evals" / "results.json").write_text('{"score": 0.5}\n')
        _ = (target / "evals" / "eval.yaml").write_text(_EVAL_YAML)
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def test_external_lint_generate_check_and_validate_hooks(tmp_path: Path) -> None:
    before = _fixture(tmp_path)
    repo_arg = ["--repo-root", str(tmp_path)]

    def generate(root: Path, *, check: bool) -> Ok[_ExternalReceipt]:
        assert root == tmp_path
        assert check
        matches = sorted(root.glob("plugins/*/skills/*/evals/eval.yaml"))
        assert all(item.read_text() == _EVAL_YAML for item in matches)
        return Ok(_ExternalReceipt(checked=len(matches)))

    def validate(
        root: Path, *, all_results: bool, result_path: Path | None
    ) -> Ok[_ExternalReceipt]:
        assert root == tmp_path
        assert all_results
        assert result_path is None
        matches = sorted(root.glob("plugins/*/skills/*/evals/results.json"))
        assert all(json.loads(item.read_text())["score"] == 0.5 for item in matches)
        return Ok(_ExternalReceipt(checked=len(matches)))

    cli = CliRunner()
    lint_app = create_skill_lint_app()
    linted = cli.invoke(lint_app, ["--all-plugins", *repo_arg])
    assert linted.exit_code == 0, linted.output
    envelope = json.loads(linted.stdout)
    assert envelope["schema_version"] == "harness-eval-envelope/v1"
    assert envelope["data"]["validated_skills"] == ["demo-skill", "other-skill"]
    plugin = cli.invoke(lint_app, ["--plugin-dir", "plugins/alpha", *repo_arg])
    assert plugin.exit_code == 0, plugin.output
    assert json.loads(plugin.stdout)["data"]["validated_skills"] == ["demo-skill"]
    app = create_skill_eval_app(hooks=WorkflowHooks(generate=generate, validate_results=validate))
    for argv in (["generate", "--check"], ["validate-results", "--all"]):
        result = cli.invoke(app, [*argv, *repo_arg])
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["mutations"] == "none"
        assert json.loads(result.stdout)["data"]["checked"] == 2
    assert {
        path.relative_to(tmp_path).as_posix(): path.read_bytes()
        for path in tmp_path.rglob("*")
        if path.is_file()
    } == before


def test_external_gate_refusal_score_merge_and_purge(tmp_path: Path) -> None:
    before = _fixture(tmp_path)
    run_dir = Path("scratch/skill-eval/run")
    run = tmp_path / run_dir
    run.mkdir(parents=True, mode=0o700)
    _ = (run / "candidate.SKILL.md").write_text("# Candidate\n")
    _ = (run / "protocol.json").write_text(
        json.dumps(
            {
                "campaign_id": "run",
                "seed": 5,
                "budget": {"max_wall_seconds": 60},
                "arms": [
                    {"arm_id": name, "harness": "codex", "auth": {"auth_mode": "subscription"}}
                    for name in ("baseline", "candidate")
                ],
                "tasks": [{"task_id": "holdout", "prompt": "task", "split": "test"}],
            }
        )
    )
    runner = FakeSubprocessPort()
    runner.results[("runner",)] = SubprocessResult(
        returncode=0,
        stdout='{"baseline":1,"candidate":0}',
        stderr="",
        timed_out=False,
        duration_ms=1.0,
    )
    app = create_skill_eval_app(
        services=WorkflowServices(runner=runner, custody=FakeHmacCustodyPort(), environment={})
    )
    cli = CliRunner()
    opts = ["--repo-root", str(tmp_path), "--run-dir", str(run_dir)]
    denied = cli.invoke(
        app,
        [
            "gate",
            *opts,
            "--protocol",
            str(run_dir / "protocol.json"),
            "--runner-cmd",
            "runner",
            "--skill",
            "demo-skill",
            "--skill-path",
            "plugins/alpha/skills/demo-skill/SKILL.md",
        ],
    )
    assert denied.exit_code == 1, denied.output
    assert json.loads(denied.stdout)["reason_code"] == "lift_below_threshold"
    denied = cli.invoke(app, ["promote", *opts])
    assert denied.exit_code == 1, denied.output
    assert not (run / "promotion.patch").exists()
    for lane in ("first", "second"):
        score_file = run / f"{lane}.json"
        _ = score_file.write_text(
            json.dumps({"scores": [{"lane_id": lane, "task_id": "task", "score": 0.5}]})
        )
        scored = cli.invoke(app, ["lanes-score", *opts, "--scores", str(score_file)])
        assert scored.exit_code == 0, scored.output
    assert [row["lane_id"] for row in json.loads(scored.stdout)["data"]["scores"]] == [
        "first",
        "second",
    ]
    unsafe = cli.invoke(app, ["purge", "--repo-root", str(tmp_path), "--run-dir", "plugins/alpha"])
    assert unsafe.exit_code == 5, unsafe.output
    purged = cli.invoke(app, ["purge", *opts])
    assert purged.exit_code == 0, purged.output
    assert not run.exists()
    assert {
        path.relative_to(tmp_path).as_posix(): path.read_bytes()
        for path in (tmp_path / "plugins").rglob("*")
        if path.is_file()
    } == before


def test_production_source_has_no_sibling_repo_paths() -> None:
    root = Path(__file__).resolve().parents[2]
    sources = tuple(root.glob("packages/*/src/**/*.py"))
    assert sources
    violations: list[str] = []
    for path in sources:
        relative = path.relative_to(root)
        tree = ast.parse(path.read_bytes(), filename=str(relative))
        for node in ast.walk(tree):
            if _sibling_path_literal(node):
                violations.append(f"{relative}:{node.lineno}")
    assert violations == []


def _sibling_path_literal(node: ast.AST) -> bool:
    if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
        return False
    value = node.value.replace("\\", "/")
    return value.strip() == "artagon-scripts" or "/artagon-scripts/" in f"/{value}/"


def _write_production_external_repo(root: Path) -> Path:
    import hashlib

    from artagon_eval_skills.generator import generate_repo_skill_evals

    for plugin, slug, body in (
        (
            "artagon-alpha",
            "exec-basic",
            "# Alpha\n\n### Phase 1: Basic Inspection\n\nSupports basic search/fetch.\n",
        ),
        (
            "artagon-beta",
            "other-skill",
            '# Beta\n\n```yaml\nsnippet: "orders\\\\n\\\\n@app.task(bind=True)\\\\ndef f(): pass"\n```\n',
        ),
    ):
        skill = root / "plugins" / plugin / "skills" / slug
        (skill / "evals").mkdir(parents=True)
        _ = (skill / "SKILL.md").write_text(
            f"---\nname: {slug}\ndescription: Run {slug} safely.\n---\n\n{body}",
            encoding="utf-8",
        )
        cases = [
            {
                "id": idx,
                "split": split,
                "task_family": f"family-{idx}",
                "prompt": f"Run {slug} task {idx}.",
                "expected_output": f"Output {idx}.",
                "expectations": [f"Includes format {idx}."],
            }
            for idx, split in enumerate(("train", "val", "test"), start=1)
        ]
        _ = (skill / "evals" / "evals.json").write_text(
            json.dumps(
                {
                    "skill_name": slug,
                    "contract_version": "artagon/skill-evals/v2",
                    "evals": cases,
                }
            ),
            encoding="utf-8",
        )
        _ = (skill / "evals" / "trigger-evals.json").write_text(
            json.dumps(
                [
                    {"query": f"Trigger {slug} {idx}", "should_trigger": idx != 2, "split": split}
                    for idx, split in enumerate(("train", "val", "test"), start=1)
                ]
            ),
            encoding="utf-8",
        )

    assert isinstance(generate_repo_skill_evals(root), Ok)

    ref = {"ref": "symbolic:evidence", "sha256": "0" * 64}
    summary = {
        "schema": "artagon/skill-eval-result/v1",
        "plugin": "artagon-alpha",
        "run_id": "run-1",
        "source": {"ref": "symbolic:source", "sha256": "0" * 64},
        "cases": {"ref": "symbolic:cases", "sha256": "0" * 64},
        "rubric_version": "plan-v1",
        "adapter_version": "adapter-1",
        "evaluation_tier": "plan",
        "partial": False,
        "legacy": False,
        "legacy_reason": None,
        "eligible_for_scoring": True,
        "lanes": {"main": {"cli": "claude", "requested_model": "opus", "observed_model": "opus"}},
        "results": {
            "main": [{"case_id": "c1", "passed": True, "score": 1.0, "evidence_refs": [ref]}]
        },
        "evidence_refs": [ref],
    }
    alpha_results = root / "plugins" / "artagon-alpha" / "evals" / "results"
    alpha_results.mkdir(parents=True)
    _ = (alpha_results / "2026-12-01-claude.json").write_text(json.dumps(summary), encoding="utf-8")

    beta_results = root / "plugins" / "artagon-beta" / "evals" / "results"
    beta_results.mkdir(parents=True)
    historical_path = beta_results / "2026-11-03-agy.json"
    historical_bytes = json.dumps(
        {
            "plugin": "artagon-beta",
            "cli": "agy",
            "lanes": [{"lane": "argon", "model": "gemini"}],
            "selection": {"argon": {"hit": 1, "of": 1}},
        }
    ).encode("utf-8")
    _ = historical_path.write_bytes(historical_bytes)
    manifest = {
        "schema": "artagon/skill-eval-legacy-corrections/v1",
        "plugin": "artagon-beta",
        "files": [
            {
                "file": historical_path.name,
                "sha256": hashlib.sha256(historical_bytes).hexdigest(),
                "legacy": True,
                "status": "legacy_unbound",
                "partial": None,
                "evaluation_tier": "plan",
                "eligible_for_scoring": False,
                "eligible_for_native": False,
                "declared_plugin": "artagon-beta",
                "declared_cli": "agy",
                "declared_lanes": ["argon"],
                "undeclared_lane_tables": {},
                "unknown_provenance": [
                    "run_id",
                    "source_digest",
                    "case_digest",
                    "rubric_version",
                    "adapter_version",
                    "requested_model",
                    "observed_model",
                    "evidence_refs",
                ],
                "reason": "Historical plan grading.",
            }
        ],
    }
    _ = (beta_results / "legacy_corrections.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )
    return historical_path


def test_wired_cli_entrypoints_external_repo_readonly_parity(tmp_path: Path) -> None:
    from artagon_eval_skills.cli.app import app as prod_skill_eval_app
    from artagon_eval_skills.cli.lint import app as prod_skill_lint_app

    historical_path = _write_production_external_repo(tmp_path)
    before = {
        path.relative_to(tmp_path).as_posix(): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in tmp_path.rglob("*")
        if path.is_file()
    }
    cli = CliRunner()
    repo_arg = ["--repo-root", str(tmp_path)]

    gen_check = cli.invoke(prod_skill_eval_app, ["generate", "--check", *repo_arg])
    assert gen_check.exit_code == 0, gen_check.output
    gen_env = json.loads(gen_check.stdout)
    assert gen_env["mutations"] == "none"
    assert gen_env["data"]["skills_processed"] == 2

    val_all = cli.invoke(prod_skill_eval_app, ["validate-results", "--all", *repo_arg])
    assert val_all.exit_code == 0, val_all.output
    val_env = json.loads(val_all.stdout)
    assert val_env["mutations"] == "none"
    assert val_env["data"] == {
        "checked": 3,
        "summaries_checked": 1,
        "eligible_count": 1,
        "legacy_manifests_checked": 1,
        "legacy_audited_checked": 1,
    }

    val_one = cli.invoke(
        prod_skill_eval_app,
        [
            "validate-results",
            "--result",
            "plugins/artagon-alpha/evals/results/2026-12-01-claude.json",
            *repo_arg,
        ],
    )
    assert val_one.exit_code == 0, val_one.output
    assert json.loads(val_one.stdout)["data"]["checked"] == 1

    for target_app, argv in (
        (prod_skill_lint_app, ["--all-plugins", *repo_arg]),
        (prod_skill_eval_app, ["lint", "--all-plugins", *repo_arg]),
    ):
        linted = cli.invoke(target_app, argv)
        assert linted.exit_code == 0, linted.output
        lint_env = json.loads(linted.stdout)
        assert lint_env["mutations"] == "none"
        assert lint_env["data"]["passed_count"] == 2
        assert lint_env["data"]["validated_skills"] == ["exec-basic", "other-skill"]

    after = {
        path.relative_to(tmp_path).as_posix(): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in tmp_path.rglob("*")
        if path.is_file()
    }
    assert after == before

    # Tampering a legacy historical file must fail closed on SHA-256 verification.
    _ = historical_path.write_text(
        '{"plugin":"artagon-beta","cli":"agy","lanes":[]}', encoding="utf-8"
    )
    tampered = cli.invoke(prod_skill_eval_app, ["validate-results", "--all", *repo_arg])
    assert tampered.exit_code == 2, tampered.output
    assert json.loads(tampered.stdout)["reason_code"] == "legacy_summary_sha256_mismatch"
