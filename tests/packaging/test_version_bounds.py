"""Check declared dependency bounds against the Nix version receipt."""

from __future__ import annotations

import ast
import json
import tomllib
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[2]
DEV_ONLY_EXCLUSIONS = frozenset(
    {
        "import-linter",
        "pytest-cov",
        "pytest-xdist",
        "types-jsonschema",
        "types-protobuf",
        "types-pyyaml",
    }
)


BANNED_PACKAGES = frozenset({"arize-phoenix", "arize-phoenix-evals"})
_LOWER_OPS = frozenset({">=", ">", "==", "~=", "==="})
_UPPER_OPS = frozenset({"<", "<=", "==", "~=", "==="})


@pytest.mark.parametrize("requirement", ["unlocked>=1", "pluggy>=2", "pluggy<2"])
def test_dependency_guard_rejects_missing_or_incompatible_bounds(requirement: str) -> None:
    with pytest.raises(AssertionError):
        _check_requirement(requirement, {"pluggy": "1.6.0"}, development=False)


@pytest.mark.parametrize(
    "requirement",
    [
        "arize-phoenix>=1.0,<2",
        "arize-phoenix-evals>=1.0,<2",
        "mlflow-tracing>=3.18.0",
        "mlflow-tracing<4",
        "pluggy>=2,<3",
    ],
)
def test_adapter_optional_dependency_guard_rejects_banned_or_unbounded(requirement: str) -> None:
    with pytest.raises(AssertionError):
        _check_requirement(
            requirement,
            {"pluggy": "1.6.0"},
            development=False,
            adapter_optional=True,
        )


def _check_requirement(
    raw: str,
    versions: dict[str, str],
    *,
    development: bool,
    adapter_optional: bool = False,
) -> None:
    requirement = Requirement(raw)
    name = canonicalize_name(requirement.name)
    assert name not in BANNED_PACKAGES, f"Banned license package declared: {raw}"
    if development and name in DEV_ONLY_EXCLUSIONS:
        return
    if adapter_optional and name not in versions:
        ops = {item.operator for item in requirement.specifier}
        assert ops & _LOWER_OPS, f"Missing lower bound for optional adapter dep {raw}"
        assert ops & _UPPER_OPS, f"Missing upper bound for optional adapter dep {raw}"
        return
    assert name in versions, f"Missing locked version for {raw}"
    assert Version(versions[name]) in requirement.specifier, (
        f"Locked {name}=={versions[name]} does not satisfy {raw}"
    )
    assert requirement.specifier or name.startswith("artagon-eval-"), (
        f"Missing lower bound for {raw}"
    )
    if requirement.specifier:
        assert any(item.operator in _LOWER_OPS for item in requirement.specifier), (
            f"Missing lower bound for {raw}"
        )


def test_declared_dependencies_match_locked_versions() -> None:
    paths = (ROOT / "pyproject.toml", *sorted((ROOT / "packages").glob("*/pyproject.toml")))
    projects = [(path, tomllib.loads(path.read_text(encoding="utf-8"))) for path in paths]
    receipt = json.loads((ROOT / "nix/locked-versions.json").read_text(encoding="utf-8"))
    versions = {
        canonicalize_name(name): version
        for section in ("packages", "tools")
        for name, version in receipt[section].items()
    }
    versions.update(
        {
            canonicalize_name(project["project"]["name"]): project["project"]["version"]
            for _, project in projects
        }
    )
    for path, project in projects:
        is_adapter = path.parent.parent == ROOT / "packages" and path.parent.name not in (
            "artagon-eval-core",
            "artagon-eval-skills",
        )
        metadata = project["project"]
        for group in (
            project.get("build-system", {}).get("requires", ()),
            metadata.get("dependencies", ()),
        ):
            for raw in group:
                _check_requirement(raw, versions, development=False)
        for group in metadata.get("optional-dependencies", {}).values():
            for raw in group:
                _check_requirement(raw, versions, development=False, adapter_optional=is_adapter)
        for group_name, group in project.get("dependency-groups", {}).items():
            for raw in group:
                _check_requirement(raw, versions, development=group_name == "dev")


def _literal_tuple(path: Path, name: str) -> tuple[str, ...]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in tree.body:
        value_node = _assignment_value(node, name)
        if value_node is not None:
            value = ast.literal_eval(value_node)
            assert isinstance(value, tuple)
            assert all(isinstance(item, str) for item in value)
            return value
    raise AssertionError(f"{name} missing from {path}")


def _assignment_value(node: ast.stmt, name: str) -> ast.expr | None:
    if (
        isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id == name
    ):
        return node.value
    if isinstance(node, ast.Assign) and any(
        isinstance(target, ast.Name) and target.id == name for target in node.targets
    ):
        return node.value
    return None


def test_launcher_billing_tuple_matches_canonical_when_present() -> None:
    canonical = ROOT / "packages/artagon-eval-core/src/artagon_eval_core/domain/billing.py"
    expected = _literal_tuple(canonical, "METERED_BILLING_ENV_VARS")
    for launcher in (ROOT / "scripts/harness-eval.py", ROOT / "scripts/harness-eval-nix-check.py"):
        if launcher.exists():
            assert _literal_tuple(launcher, "METERED_BILLING_ENV_VARS") == expected
