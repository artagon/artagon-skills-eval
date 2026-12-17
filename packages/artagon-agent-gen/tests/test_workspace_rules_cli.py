"""End-to-end CLI, cold-start isolation, schema, and confidential drift redaction tests for `rules`."""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import cast

import jsonschema
from typer.testing import CliRunner

from artagon_agent_gen.cli.app import CLI_VERSION, app
from artagon_agent_gen.domain.errors import ExitCode


def _setup_workspace(root: Path) -> tuple[Path, Path]:
    authoring = root / "authoring" / "rules"
    bodies = authoring / "bodies"
    bodies.mkdir(parents=True, exist_ok=True)
    _ = (root / "AGENTS.md").write_text("# AGENTS\nUnchanged.\n", encoding="utf-8")
    _ = (bodies / "py_rule_sample.md").write_text("# Python Rule\n\nBody.\n", encoding="utf-8")
    bundle = authoring / "bundle.yaml"
    _ = bundle.write_text(
        textwrap.dedent(
            """\
            schema_version: "rule-gen/v2"
            project_tokens: ["artagon-skills-eval"]
            rules:
              - slug: py_rule_sample
                scope: generic
                description: "Sample Python rule."
                body:
                  kind: file
                  path: "bodies/py_rule_sample.md"
                claude:
                  kind: paths
                  paths: ["**/*.py"]
                antigravity:
                  kind: glob
                  globs: ["**/*.py", "*.py"]
            exec_policies:
              - slug: py_rule_uv
                header: "Generic uv rule"
                rules:
                  - pattern: [["pip", "pip3"], "install"]
                    decision: forbidden
                    justification: "Use uv."
                    match: [["pip", "install", "ruff"]]
                    not_match: [["uv", "sync"]]
            """
        ),
        encoding="utf-8",
    )
    policy = authoring / "policy.yaml"
    _ = policy.write_text(
        textwrap.dedent(
            """\
            schema_version: "rule-policy/v1"
            generic_prefixes: ["py_rule_"]
            project_prefixes: ["ase_rule_"]
            codex_prefixes: ["py_rule_"]
            required_project_tokens: ["artagon-skills-eval"]
            require_paired_claude_and_antigravity: true
            required_rule_slugs: ["py_rule_sample"]
            required_codex_policy_slugs: ["py_rule_uv"]
            require_non_empty_exec_policies: true
            min_codex_forbidden_rules: 1
            """
        ),
        encoding="utf-8",
    )
    return bundle, policy


def test_rules_group_help_and_cold_start_import_isolation() -> None:
    runner = CliRunner()
    root_help = runner.invoke(app, ["--help"])
    assert root_help.exit_code == 0
    assert "rules" in root_help.stdout

    rules_help = runner.invoke(app, ["rules", "--help"])
    assert rules_help.exit_code == 0
    for sub in ("compile", "check", "validate", "schema"):
        assert sub in rules_help.stdout

    # Subprocess cold-start probe: --help and --version stay free of heavy lazy deps.
    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; from artagon_agent_gen.cli.app import app; "
                "from typer.testing import CliRunner; "
                "r = CliRunner().invoke(app, ['--help']); "
                "assert r.exit_code == 0; "
                "bad = [m for m in ('yaml', 'pydantic', 'expression', 'jsonschema', "
                "'referencing', 'markdown_it') if m in sys.modules]; "
                "assert not bad, bad"
            ),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert probe.returncode == 0, probe.stderr
    ver = runner.invoke(app, ["--version"])
    assert ver.exit_code == 0
    assert CLI_VERSION in ver.stdout


def test_rules_cli_end_to_end_compile_check_validate_schema_and_redaction(tmp_path: Path) -> None:
    runner = CliRunner()
    bundle, policy = _setup_workspace(tmp_path)
    agents_before = (tmp_path / "AGENTS.md").read_bytes()

    # Validate text & json.
    val_txt = runner.invoke(app, ["rules", "validate", str(bundle), "--policy", str(policy)])
    assert val_txt.exit_code == 0
    val_json = runner.invoke(
        app, ["rules", "validate", str(bundle), "--policy", str(policy), "--format", "json"]
    )
    assert val_json.exit_code == 0
    val_doc = cast("dict[str, object]", json.loads(val_json.stdout))
    assert val_doc["ok"] is True
    assert val_doc["file_count"] == 3

    # Schema exports valid Draft 2020-12 JSON Schema for both bundle and policy.
    for target in ("bundle", "policy"):
        sch = runner.invoke(app, ["rules", "schema", "--target", target])
        assert sch.exit_code == 0
        jsonschema.Draft202012Validator.check_schema(json.loads(sch.stdout))

    # Dry-run does not mutate disk.
    dry = runner.invoke(
        app,
        [
            "rules",
            "compile",
            str(bundle),
            "--policy",
            str(policy),
            "--layout",
            "workspace",
            "--root",
            str(tmp_path),
            "--dry-run",
            "--format",
            "json",
        ],
    )
    assert dry.exit_code == 0
    assert not (tmp_path / ".claude").exists()

    # Real compile creates files cleanly and second compile is idempotent.
    comp1 = runner.invoke(
        app,
        [
            "rules",
            "compile",
            str(bundle),
            "--policy",
            str(policy),
            "--layout",
            "workspace",
            "--root",
            str(tmp_path),
            "--format",
            "json",
        ],
    )
    assert comp1.exit_code == 0
    comp1_doc = cast("dict[str, object]", json.loads(comp1.stdout))
    assert len(cast("list[object]", comp1_doc["written"])) == 3

    comp2 = runner.invoke(
        app,
        [
            "rules",
            "compile",
            str(bundle),
            "--policy",
            str(policy),
            "--layout",
            "workspace",
            "--root",
            str(tmp_path),
            "--format",
            "json",
        ],
    )
    assert comp2.exit_code == 0
    comp2_doc = cast("dict[str, object]", json.loads(comp2.stdout))
    assert comp2_doc["written"] == []
    assert len(cast("list[object]", comp2_doc["unchanged"])) == 3

    # Check passes cleanly.
    chk_ok = runner.invoke(
        app,
        [
            "rules",
            "check",
            str(bundle),
            "--policy",
            str(policy),
            "--layout",
            "workspace",
            "--root",
            str(tmp_path),
        ],
    )
    assert chk_ok.exit_code == 0
    assert (tmp_path / "AGENTS.md").read_bytes() == agents_before

    # Confidential drift canary MUST exit 10 and never appear on stdout or stderr in text or JSON.
    canary = "CONFIDENTIAL-CLI-CANARY-7731-TOPSECRET"
    _ = (tmp_path / ".claude" / "rules" / "py_rule_sample.md").write_text(
        f"# Modified\n{canary}\n", encoding="utf-8"
    )
    for fmt in ("text", "json"):
        drifted = runner.invoke(
            app,
            [
                "rules",
                "check",
                str(bundle),
                "--policy",
                str(policy),
                "--layout",
                "workspace",
                "--root",
                str(tmp_path),
                "--format",
                fmt,
            ],
        )
        assert drifted.exit_code == int(ExitCode.DRIFT)
        assert canary not in drifted.stdout
        assert canary not in drifted.stderr
        if fmt == "json":
            doc = cast("dict[str, object]", json.loads(drifted.stdout))
            assert doc["exit_code"] == int(ExitCode.DRIFT)


def test_rules_cli_rejects_self_weakening_bundle_with_exit_policy(tmp_path: Path) -> None:
    runner = CliRunner()
    bundle, policy = _setup_workspace(tmp_path)
    # Remove project_tokens from bundle.yaml -> independent policy MUST fail with ExitCode.POLICY (3).
    text = bundle.read_text("utf-8").replace(
        'project_tokens: ["artagon-skills-eval"]', "project_tokens: []"
    )
    _ = bundle.write_text(text, encoding="utf-8")

    res = runner.invoke(
        app,
        [
            "rules",
            "check",
            str(bundle),
            "--policy",
            str(policy),
            "--layout",
            "workspace",
            "--root",
            str(tmp_path),
            "--format",
            "json",
        ],
    )
    assert res.exit_code == int(ExitCode.POLICY)
    doc = cast("dict[str, object]", json.loads(res.stdout))
    assert doc["reason_code"] == "policy_violation"
