"""Regression tests for ADR-0006 staging and offline packaging checks."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path

import pytest
from expression import Error, Ok
from typer.testing import CliRunner

from artagon_eval_core.domain.errors import IsolationTamperError
from artagon_eval_core.packaging.boundary_check import check_workspace_boundaries
from artagon_eval_core.packaging.nix_check import app
from artagon_eval_core.packaging.selfcheck import run_offline_selfcheck
from artagon_eval_core.packaging.staging import (
    FORBIDDEN_ROOT_NAMES,
    STAGE_MANIFEST_NAME,
    stage_environment,
)

_WORKSPACE = Path(__file__).resolve().parents[2]
_DIRECTORIES = (
    "scripts",
    "src",
    *(
        f"packages/artagon-eval-{name}/src"
        for name in (
            "core",
            "skills",
            "waza",
            "dspy",
            "skillopt",
            "evoskill",
            "skillspec",
            "observability",
        )
    ),
    "packages/artagon-eval-core/tests",
    "packages/artagon-eval-skills/tests",
    "tests",
)
_FILES = (
    "flake.nix",
    "flake.lock",
    "pyproject.toml",
    "README.md",
    "nix/locked-versions.json",
    *(
        f"packages/artagon-eval-{name}/pyproject.toml"
        for name in (
            "core",
            "skills",
            "waza",
            "dspy",
            "skillopt",
            "evoskill",
            "skillspec",
            "observability",
        )
    ),
)


@pytest.fixture
def source(tmp_path: Path) -> Path:
    root = tmp_path.resolve() / "repo"
    for relative in _DIRECTORIES:
        (root / relative).mkdir(parents=True)
    for relative in _FILES:
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(relative.encode())
    return root


def test_stage_manifest_and_permissions(source: Path) -> None:
    target = source.parent / "stage"
    result = stage_environment(source, stage_dir=target)
    assert isinstance(result, Ok)
    manifest = result.ok
    assert manifest.stage_dir == target
    assert target.stat().st_mode & 0o777 == 0o700
    assert {entry.path: entry.sha256 for entry in manifest.files} == {
        path: hashlib.sha256(path.encode()).hexdigest() for path in _FILES
    }
    assert (target / "flake.nix").read_bytes() == b"flake.nix"
    receipt = target / STAGE_MANIFEST_NAME
    assert json.loads(receipt.read_text(encoding="utf-8")) == {
        "files": [{"path": entry.path, "sha256": entry.sha256} for entry in manifest.files]
    }
    assert receipt.stat().st_mode & 0o777 == 0o600
    assert isinstance(stage_environment(source, stage_dir=target), Error)


@pytest.mark.parametrize("name", sorted(FORBIDDEN_ROOT_NAMES))
def test_stage_rejects_forbidden_root(source: Path, name: str) -> None:
    (source / name).touch()
    target = source.parent / "stage"
    result = stage_environment(source, stage_dir=target)
    assert isinstance(result, Error)
    assert isinstance(result.error, IsolationTamperError)
    assert not target.exists()


@pytest.mark.parametrize(
    "unsafe",
    [
        "missing",
        "symlink",
        "parent_symlink",
        "root_symlink",
        "nested_forbidden",
        "agents",
        "holdout",
        "inside",
    ],
)
def test_stage_rejects_unsafe_inputs(source: Path, unsafe: str) -> None:
    target = source.parent / "stage"
    if unsafe == "missing":
        (source / "flake.lock").unlink()
    elif unsafe == "symlink":
        (source / "src" / "link").symlink_to(source / "flake.nix")
    elif unsafe == "parent_symlink":
        (source / "nix").rename(source / "actual-nix")
        (source / "nix").symlink_to("actual-nix", target_is_directory=True)
    elif unsafe == "root_symlink":
        link = source.parent / "linked-repo"
        link.symlink_to(source, target_is_directory=True)
        source = link
    elif unsafe == "nested_forbidden":
        (source / "src" / ".env").touch()
    elif unsafe == "agents":
        (source / "src" / ".agents").mkdir()
    elif unsafe == "holdout":
        (source / "src" / "eval.holdout.yaml").touch()
    else:
        target = source / "stage"
    result = stage_environment(source, stage_dir=target)
    assert isinstance(result, Error)
    assert isinstance(result.error, IsolationTamperError)
    assert not target.exists()


def test_workspace_boundaries_are_clean() -> None:
    assert check_workspace_boundaries(_WORKSPACE) == ()


def test_stage_rejects_hardlink_to_unlisted_file(source: Path) -> None:
    outside = source.parent / "nonpublic"
    outside.write_bytes(b"synthetic fixture")
    os.link(outside, source / "src" / "linked.py")
    target = source.parent / "stage"
    result = stage_environment(source, stage_dir=target)
    assert isinstance(result, Error)
    assert isinstance(result.error, IsolationTamperError)
    assert not target.exists()


@pytest.mark.parametrize(
    ("module", "statement", "contract"),
    [
        ("artagon_eval_core/domain/a.py", "import artagon_eval_core.runtime", "FCIS layers"),
        ("artagon_eval_core/domain/a.py", "import artagon_eval_core.store", "FCIS layers"),
        ("artagon_eval_core/store/a.py", "import artagon_eval_core.cli", "FCIS layers"),
        ("artagon_eval_core/store/a.py", "import artagon_eval_core.shell", "FCIS layers"),
        ("artagon_eval_core/domain/a.py", "import subprocess", "pure domain"),
        ("artagon_eval_core/shims/a.py", "import pydantic", "ADR-0012 shims"),
        ("artagon_eval_core/a.py", "import artagon_eval_waza", "core and skills adapter isolation"),
        ("artagon_eval_waza/a.py", "import artagon_eval_dspy", "adapter independence"),
        ("artagon_eval_skills/a.py", "import skills_ref", "skills-ref isolation"),
    ],
)
def test_boundary_contracts(tmp_path: Path, module: str, statement: str, contract: str) -> None:
    member = module.split("/")[0].replace("_", "-")
    path = tmp_path / "packages" / member / "src" / module
    path.parent.mkdir(parents=True)
    path.write_text(statement, encoding="utf-8")
    assert any(contract in finding for finding in check_workspace_boundaries(tmp_path))


def test_boundary_follows_relative_and_transitive_imports(tmp_path: Path) -> None:
    package = tmp_path / "packages/artagon-eval-core/src/artagon_eval_core/domain"
    package.mkdir(parents=True)
    (package / "a.py").write_text("from . import b\n", encoding="utf-8")
    (package / "b.py").write_text("import subprocess\n", encoding="utf-8")
    findings = check_workspace_boundaries(tmp_path)
    assert any("a.py:1: pure domain" in finding and " -> " in finding for finding in findings)


@pytest.fixture
def selfcheck_root(tmp_path: Path) -> Path:
    data = Path("packages/artagon-eval-core/src/artagon_eval_core/data")
    shutil.copytree(_WORKSPACE / data, tmp_path / data)
    (tmp_path / "nix").mkdir()
    shutil.copy2(_WORKSPACE / "nix/locked-versions.json", tmp_path / "nix/locked-versions.json")
    (tmp_path / data.parent / "__init__.py").touch()
    return tmp_path


def test_offline_selfcheck(selfcheck_root: Path) -> None:
    assert isinstance(run_offline_selfcheck(_WORKSPACE), Ok)
    assert isinstance(run_offline_selfcheck(selfcheck_root), Ok)


@pytest.mark.parametrize(
    "fault",
    [
        "schema_missing",
        "schema_invalid",
        "schema_link",
        "schema_root_link",
        "harness_missing",
        "harness_invalid",
        "receipt_invalid",
        "boundary",
    ],
)
def test_offline_selfcheck_rejects_unsafe_inputs(selfcheck_root: Path, fault: str) -> None:
    data = selfcheck_root / "packages/artagon-eval-core/src/artagon_eval_core/data"
    schemas = data / "schemas"
    schema = schemas / "cassette.schema.json"
    harness = data / "harnesses/codex.yaml"
    if fault == "schema_missing":
        schema.unlink()
    elif fault == "schema_invalid":
        schema.write_text('{"type": 17}', encoding="utf-8")
    elif fault == "schema_link":
        (schemas / "unsafe.json").symlink_to("cassette.schema.json")
    elif fault == "schema_root_link":
        schemas.rename(data / "real-schemas")
        schemas.symlink_to("real-schemas", target_is_directory=True)
    elif fault == "harness_missing":
        harness.unlink()
    elif fault == "harness_invalid":
        harness.write_text("harness: wrong\n", encoding="utf-8")
    elif fault == "receipt_invalid":
        (selfcheck_root / "nix/locked-versions.json").write_text("{}", encoding="utf-8")
    else:
        domain = data.parent / "domain"
        domain.mkdir()
        (domain / "bad.py").write_text("import subprocess\n", encoding="utf-8")
    assert isinstance(run_offline_selfcheck(selfcheck_root), Error)


def test_offline_selfcheck_rejects_incomplete_harness(selfcheck_root: Path) -> None:
    relative = "packages/artagon-eval-core/src/artagon_eval_core/data/harnesses/codex.yaml"
    (selfcheck_root / relative).write_text("harness: codex\n", encoding="utf-8")
    assert isinstance(run_offline_selfcheck(selfcheck_root), Error)


def test_offline_cli_forms(selfcheck_root: Path) -> None:
    runner = CliRunner()
    for arguments in (
        ["--repo-root", str(selfcheck_root), "--offline"],
        ["check", "--repo-root", str(selfcheck_root), "--offline"],
    ):
        result = runner.invoke(app, arguments)
        assert result.exit_code == 0, result.output
