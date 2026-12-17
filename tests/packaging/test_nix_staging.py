"""Regression tests for ADR-0006 staging and offline packaging checks."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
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
    "authoring/rules/bodies",
    "examples",
    "scripts",
    "skills",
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
    "packages/artagon-agent-gen/src",
    "packages/artagon-agent-gen/tests",
    "rust/agent-gen-hooks-rs/schemas",
    "rust/agent-gen-hooks-rs/crates",
    "tests",
)
_FILES = (
    "conftest.py",
    "flake.nix",
    "flake.lock",
    "pyproject.toml",
    "README.md",
    "authoring/rules/bundle.yaml",
    "authoring/rules/policy.yaml",
    "authoring/rules/bodies/py_rule_sample.md",
    "nix/locked-versions.json",
    "packages/artagon-agent-gen/pyproject.toml",
    "packages/artagon-agent-gen/README.md",
    "packages/artagon-agent-gen/scripts/agent-gen.py",
    "rust/agent-gen-hooks-rs/Cargo.toml",
    "rust/agent-gen-hooks-rs/Cargo.lock",
    "rust/agent-gen-hooks-rs/deny.toml",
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


def test_stage_includes_authoring_rules_and_excludes_runtime_wal_state(source: Path) -> None:
    wal_state = source / ".agent-gen-rules-state"
    wal_state.mkdir(mode=0o700)
    (wal_state / "journal.json").write_text('{"version":1,"entries":[]}', encoding="utf-8")
    target = source.parent / "stage-rules"
    result = stage_environment(source, stage_dir=target)
    assert isinstance(result, Ok)
    staged_paths = {entry.path for entry in result.ok.files}
    assert "authoring/rules/bundle.yaml" in staged_paths
    assert "authoring/rules/policy.yaml" in staged_paths
    assert "authoring/rules/bodies/py_rule_sample.md" in staged_paths
    assert not any(path.startswith(".agent-gen-rules-state") for path in staged_paths)
    assert not (target / ".agent-gen-rules-state").exists()


@pytest.mark.parametrize("name", sorted(FORBIDDEN_ROOT_NAMES))
def test_stage_ignores_unlisted_forbidden_root_entries(source: Path, name: str) -> None:
    # Root-level `.venv`, `.ntm`, `scratch`, ... are never on the allowlist, so they are
    # simply not copied; only forbidden names *inside* allowlisted trees fail closed.
    (source / name).mkdir()
    (source / name / "payload.txt").write_bytes(b"synthetic")
    target = source.parent / "stage"
    result = stage_environment(source, stage_dir=target)
    assert isinstance(result, Ok)
    assert not (target / name).exists()
    assert all(not entry.path.startswith(f"{name}/") for entry in result.ok.files)


@pytest.mark.parametrize("name", sorted(FORBIDDEN_ROOT_NAMES))
def test_stage_rejects_forbidden_names_inside_allowlisted_trees(source: Path, name: str) -> None:
    (source / "src" / name).touch()
    target = source.parent / "stage"
    result = stage_environment(source, stage_dir=target)
    assert isinstance(result, Error)
    assert isinstance(result.error, IsolationTamperError)
    assert not target.exists()


@pytest.mark.parametrize(
    "name",
    ["holdout_hash.py", "test_store_holdout_otlp.py", "holdouts_doc.md", "Holdout_Hash.py"],
)
def test_stage_allows_holdout_substring_module_names(source: Path, name: str) -> None:
    (source / "src" / name).write_bytes(b"synthetic")
    target = source.parent / "stage"
    result = stage_environment(source, stage_dir=target)
    assert isinstance(result, Ok)
    assert (target / "src" / name).read_bytes() == b"synthetic"


@pytest.mark.parametrize(
    "relative",
    [
        "src/eval.holdout.yaml",
        "src/EVAL.HOLDOUT.JSON",
        "src/holdout.yaml",
        "src/split.holdout",
        "tests/holdouts/case.yaml",
        "packages/artagon-eval-core/tests/Holdouts/x.py",
    ],
)
def test_stage_rejects_holdout_files_outside_skills(source: Path, relative: str) -> None:
    path = source / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"synthetic")
    target = source.parent / "stage"
    result = stage_environment(source, stage_dir=target)
    assert isinstance(result, Error)
    assert isinstance(result.error, IsolationTamperError)
    assert not target.exists()


def test_stage_skips_holdout_entries_under_skills(source: Path) -> None:
    evals = source / "skills" / "demo" / "evals"
    evals.mkdir(parents=True)
    (source / "skills" / "demo" / "SKILL.md").write_bytes(b"skill")
    (evals / "eval.yaml").write_bytes(b"public")
    (evals / "eval.holdout.yaml").write_bytes(b"private")
    (evals / "trigger_tests.HOLDOUT.yaml").write_bytes(b"private")
    (source / "skills" / "demo" / "holdouts").mkdir()
    (source / "skills" / "demo" / "holdouts" / "case.yaml").write_bytes(b"private")
    target = source.parent / "stage"
    result = stage_environment(source, stage_dir=target)
    assert isinstance(result, Ok)
    staged = {entry.path for entry in result.ok.files}
    assert {"skills/demo/SKILL.md", "skills/demo/evals/eval.yaml"} <= staged
    assert not any("holdout" in path.lower() for path in staged if path.startswith("skills/"))
    assert not (target / "skills" / "demo" / "holdouts").exists()


def test_stage_real_workspace_keeps_holdout_hash_and_drops_skill_holdouts(
    tmp_path: Path,
) -> None:
    target = tmp_path.resolve() / "stage"
    result = stage_environment(_WORKSPACE, stage_dir=target)
    assert isinstance(result, Ok), result
    staged = {entry.path for entry in result.ok.files}
    holdout_hash = "packages/artagon-eval-core/src/artagon_eval_core/store/holdout_hash.py"
    assert holdout_hash in staged
    assert (target / holdout_hash).is_file()
    assert any(path.startswith("skills/") for path in staged)
    assert not any("holdout" in path.lower() for path in staged if path.startswith("skills/"))
    skills_root = target / "skills"
    assert [p for p in skills_root.rglob("*") if "holdout" in p.name.lower()] == []
    assert not any(path.split("/")[0] in FORBIDDEN_ROOT_NAMES for path in staged)
    assert not any("target" in path.split("/") for path in staged)
    assert "packages/artagon-agent-gen/pyproject.toml" in staged
    assert "packages/artagon-agent-gen/scripts/agent-gen.py" in staged
    assert "scripts/agent-gen.py" in staged
    assert "rust/agent-gen-hooks-rs/Cargo.toml" in staged
    assert "conftest.py" in staged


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


def test_packaging_package_exports_resolve_lazily() -> None:
    import artagon_eval_core.packaging as packaging

    for name in packaging.__all__:
        assert getattr(packaging, name) is not None
        assert name in dir(packaging)
    assert packaging.stage_environment is stage_environment
    with pytest.raises(AttributeError, match="no_such_export"):
        _ = packaging.no_such_export  # pyright: ignore[reportAttributeAccessIssue]


def test_boundary_check_module_runs_without_runpy_warning() -> None:
    completed = subprocess.run(
        (sys.executable, "-W", "error", "-m", "artagon_eval_core.packaging.boundary_check", "."),
        cwd=_WORKSPACE,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stderr
    assert "RuntimeWarning" not in completed.stderr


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
        ("artagon_agent_gen/domain/a.py", "import subprocess", "agent-gen pure domain"),
        ("artagon_agent_gen/shims/a.py", "import pydantic", "agent-gen pure shims"),
        ("artagon_agent_gen/cli/app.py", "import pydantic", "agent-gen CLI cold-start"),
        ("artagon_agent_gen/a.py", "import artagon_eval_core", "agent-gen eval sibling isolation"),
        ("artagon_eval_core/a.py", "import artagon_agent_gen", "eval agent-gen sibling isolation"),
    ],
)
def test_boundary_contracts(tmp_path: Path, module: str, statement: str, contract: str) -> None:
    member = module.split("/")[0].replace("_", "-")
    path = tmp_path / "packages" / member / "src" / module
    path.parent.mkdir(parents=True)
    path.write_text(statement, encoding="utf-8")
    assert any(contract in finding for finding in check_workspace_boundaries(tmp_path))


def test_boundary_rejects_missing_package_root(tmp_path: Path) -> None:
    core_init = tmp_path / "packages/artagon-eval-core/src/artagon_eval_core/__init__.py"
    core_init.parent.mkdir(parents=True)
    core_init.touch()
    findings = check_workspace_boundaries(tmp_path)
    assert any("missing Python package root (artagon_agent_gen)" in f for f in findings)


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
    for pkg in (
        "artagon_eval_core",
        "artagon_eval_skills",
        "artagon_eval_waza",
        "artagon_eval_dspy",
        "artagon_eval_skillopt",
        "artagon_eval_evoskill",
        "artagon_eval_skillspec",
        "artagon_eval_observability",
        "artagon_agent_gen",
    ):
        init_py = tmp_path / "packages" / pkg.replace("_", "-") / "src" / pkg / "__init__.py"
        init_py.parent.mkdir(parents=True, exist_ok=True)
        init_py.touch()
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
