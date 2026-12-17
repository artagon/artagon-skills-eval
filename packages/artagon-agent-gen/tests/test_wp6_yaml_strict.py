"""WP6: strict YAML 1.1 plain-scalar/alias/tag/depth preflight and `validate --migration-audit`."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import cast

import pytest

from artagon_agent_gen.cli import main as cli_main
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.shell.loaders._migration_audit import run_migration_audit
from artagon_agent_gen.shell.loaders._yaml_strict import (
    MAX_YAML_DEPTH,
    ambiguous_scalar_kind,
    audit_yaml,
    preflight_yaml,
)
from artagon_agent_gen.shell.loaders.agents import load_agent_markdown, load_agent_yaml
from artagon_agent_gen.shell.loaders.mcp import load_mcp_policy, strict_yaml_loads

_AMBIGUOUS = [
    ("yes", "yaml11_boolean"),
    ("No", "yaml11_boolean"),
    ("ON", "yaml11_boolean"),
    ("off", "yaml11_boolean"),
    ("y", "yaml11_boolean"),
    ("N", "yaml11_boolean"),
    ("~", "yaml11_null"),
    ("1:30", "yaml11_sexagesimal"),
    ("-190:20:30.15", "yaml11_sexagesimal"),
    ("0777", "yaml11_octal"),
    ("1_000", "yaml11_numeric_underscore"),
    ("+1_000.5", "yaml11_numeric_underscore"),
    ("2024-01-31", "yaml11_timestamp"),
    ("2001-12-14t21:59:43.10-05:00", "yaml11_timestamp"),
    ("<<", "merge_key"),
]
_SAFE = [
    "true",
    "false",
    "True",
    "FALSE",
    "null",
    "",
    "0",
    "10",
    "0.5",
    "1.2.3",
    "yesno",
    "8080:80",
]


@pytest.mark.parametrize(("value", "kind"), _AMBIGUOUS)
def test_ambiguous_plain_scalars_rejected_with_coordinates(value: str, kind: str) -> None:
    assert ambiguous_scalar_kind(value) == kind
    raw = f"name: ok\nfield: {value}\n"
    with pytest.raises(DomainError) as exc_info:
        preflight_yaml(raw, source="spec.yaml")
    err = exc_info.value
    assert err.exit_code is ExitCode.VALIDATION
    assert err.reason_code is ReasonCode.VALIDATION_FAILED
    assert dict(err.details) == {"file": "spec.yaml", "line": 2, "column": 8}
    if value:
        assert value not in str(err)


@pytest.mark.parametrize("value", _SAFE)
def test_yaml12_safe_plain_scalars_accepted(value: str) -> None:
    assert ambiguous_scalar_kind(value) is None
    preflight_yaml(f"field: {value}\n", source="s.yaml")


@pytest.mark.parametrize("value", ["yes", "~", "0777", "2024-01-31", "1:30", "<<"])
def test_quoted_and_block_scalars_always_accepted(value: str) -> None:
    preflight_yaml(f"a: '{value}'\nb: \"{value}\"\nc: |\n  {value}\n", source="s.yaml")


@pytest.mark.parametrize(
    ("raw", "kind", "line", "column"),
    [
        ("base: &b {x: 1}\nother: 2\n", "anchor", 1, 7),
        ("a: 1\nb: *a\n", "alias", 2, 4),
        ("base: {x: 1}\nchild:\n  <<: {y: 2}\n", "merge_key", 3, 3),
        ("a: 1\n---\nb: 2\n", "multi_document", 2, 1),
        ("a: !!str 1\n", "tag", 1, 4),
        ("a: !custom {x: 1}\n", "tag", 1, 4),
        ("? [a, b]\n: 1\n", "non_scalar_key", 1, 3),
        ("a: 1\nb: 2\na: 3\n", "duplicate_key", 3, 1),
    ],
)
def test_structural_findings(raw: str, kind: str, line: int, column: int) -> None:
    findings = audit_yaml(raw, "doc.yaml")
    assert findings
    assert (findings[0].kind, findings[0].line, findings[0].column) == (kind, line, column)
    with pytest.raises(DomainError) as exc_info:
        preflight_yaml(raw, source="doc.yaml")
    assert dict(exc_info.value.details) == {"file": "doc.yaml", "line": line, "column": column}


def test_key_findings_keep_schema_parse_reason_code() -> None:
    with pytest.raises(DomainError) as exc_info:
        _ = strict_yaml_loads("a: 1\na: 2\n")
    assert exc_info.value.reason_code is ReasonCode.SCHEMA_PARSE_ERROR


def test_depth_budget() -> None:
    ok = "[" * MAX_YAML_DEPTH + "]" * MAX_YAML_DEPTH + "\n"
    preflight_yaml(ok, source="d.yaml")
    deep = "[" * (MAX_YAML_DEPTH + 1) + "]" * (MAX_YAML_DEPTH + 1) + "\n"
    with pytest.raises(DomainError) as exc_info:
        preflight_yaml(deep, source="d.yaml")
    assert dict(exc_info.value.details) == {
        "file": "d.yaml",
        "line": 1,
        "column": MAX_YAML_DEPTH + 1,
    }


def test_syntax_errors_defer_to_loader_and_audit_reports_them() -> None:
    preflight_yaml("a: [1, 2\n", source="x.yaml")
    with pytest.raises(DomainError) as exc_info:
        _ = strict_yaml_loads("a: [1, 2\n")
    assert exc_info.value.reason_code is ReasonCode.SCHEMA_PARSE_ERROR
    assert audit_yaml("a: [1, 2\n", "x.yaml")[-1].kind == "syntax_error"


def _write(path: Path, text: str) -> None:
    _ = path.write_text(text, encoding="utf-8")


def test_loaders_run_preflight_with_sources_and_line_offset(tmp_path: Path) -> None:
    md = tmp_path / "x.agent-template.md"
    _write(md, "---\nname: x\nflag: on\n---\nBody\n")
    with pytest.raises(DomainError) as md_err:
        _ = load_agent_markdown(md)
    assert dict(md_err.value.details) == {"file": "<agent-frontmatter>", "line": 3, "column": 7}
    agent_yaml = tmp_path / "agents.yaml"
    _write(agent_yaml, "name: x\nwhen: 2024-01-01\n")
    with pytest.raises(DomainError) as yaml_err:
        _ = load_agent_yaml(agent_yaml)
    assert dict(yaml_err.value.details) == {"file": "agents.yaml", "line": 2, "column": 7}
    policy = tmp_path / "policy.yaml"
    _write(policy, "preset: &p strict\n")
    with pytest.raises(DomainError) as mcp_err:
        _ = load_mcp_policy(policy)
    assert dict(mcp_err.value.details) == {"file": "<mcp-yaml>", "line": 1, "column": 9}
    assert strict_yaml_loads("a: 'on'\nb: true\n") == {"a": "on", "b": True}


def _make_audit_tree(root: Path) -> None:
    (root / "agents").mkdir()
    _write(root / "agents" / "ok.yaml", "name: fine\nflag: true\n")
    _write(root / "agents" / "bad.yml", "flag: yes\nwhen: 2024-01-01\n")
    _write(root / "agents" / "alias.yaml", "a: &x 1\nb: *x\n")
    _write(root / "agent.agent-template.md", "---\nname: x\nenabled: off\n---\nBody\n")
    _write(root / "spec.py", "def build_bundle():\n    return None\n")
    _write(root / "helper.py", "print('not a spec')\n")
    (root / ".git").mkdir()
    _write(root / ".git" / "x.yaml", "a: yes\n")
    outside = root.parent / f"{root.name}-outside.yaml"
    _write(outside, "a: yes\n")
    os.symlink(outside, root / "link.yaml")


def _json_out(capsys: pytest.CaptureFixture[str]) -> dict[str, object]:
    return cast("dict[str, object]", json.loads(capsys.readouterr().out))


def test_migration_audit_inventory(tmp_path: Path) -> None:
    root = tmp_path / "specs"
    root.mkdir()
    _make_audit_tree(root)
    report = run_migration_audit(root)
    assert not report.clean
    assert report.legacy_python_specs == ["spec.py"]
    assert report.skipped_symlinks == 1
    got = {(f.source, f.kind, f.line, f.column) for f in report.yaml_findings}
    assert got == {
        ("agents/bad.yml", "yaml11_boolean", 1, 7),
        ("agents/bad.yml", "yaml11_timestamp", 2, 7),
        ("agents/alias.yaml", "anchor", 1, 4),
        ("agents/alias.yaml", "alias", 2, 4),
        ("agent.agent-template.md", "yaml11_boolean", 3, 10),
    }


def test_migration_audit_cli_json_and_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "specs"
    root.mkdir()
    _make_audit_tree(root)
    assert cli_main(["validate", "--migration-audit", str(root), "--format", "json"]) == 2
    payload = _json_out(capsys)
    assert payload["ok"] is False
    assert payload["exit_code"] == 2
    audit = cast("dict[str, object]", payload["migration_audit"])
    assert audit["legacy_python_specs"] == ["spec.py"]
    assert cast("dict[str, int]", audit["yaml_finding_counts"])["yaml11_boolean"] == 2
    assert cli_main(["validate", "--migration-audit", str(root)]) == 2
    assert "legacy-python-spec spec.py" in capsys.readouterr().out


def test_migration_audit_clean_and_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path / "ok.yaml", "a: 'yes'\n")
    assert cli_main(["validate", "--migration-audit", str(tmp_path), "-f", "json"]) == 0
    audit = cast("dict[str, object]", _json_out(capsys)["migration_audit"])
    assert audit["clean"] is True
    missing = tmp_path / "nope"
    assert cli_main(["validate", "--migration-audit", str(missing), "-f", "json"]) == int(
        ExitCode.IO_CONFIG
    )
    assert cli_main(["validate"]) == 2
