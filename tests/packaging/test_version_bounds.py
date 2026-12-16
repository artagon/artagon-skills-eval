"""Check declared dependency bounds against the Nix version receipt."""

from __future__ import annotations

import ast
import importlib.metadata as importlib_metadata
import json
import tomllib
from pathlib import Path
from typing import cast

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[2]
DEV_ONLY_EXCLUSIONS = frozenset(
    {
        "bandit",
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


def _closure_versions(
    receipt: dict[str, object],
    base: dict[str, str],
    package_name: str,
) -> dict[str, str]:
    closures = cast(dict[str, dict[str, str]], receipt.get("closures", {}))
    merged = dict(base)
    if package_name == "artagon-eval-skillopt" and "skillopt" in closures:
        merged.update({canonicalize_name(k): v for k, v in closures["skillopt"].items()})
    elif package_name == "artagon-agent-gen" and "agent_gen" in closures:
        merged.update({canonicalize_name(k): v for k, v in closures["agent_gen"].items()})
    return merged


def test_declared_dependencies_match_locked_versions() -> None:
    paths = (ROOT / "pyproject.toml", *sorted((ROOT / "packages").glob("*/pyproject.toml")))
    projects = [(path, tomllib.loads(path.read_text(encoding="utf-8"))) for path in paths]
    receipt = cast(
        dict[str, object],
        json.loads((ROOT / "nix/locked-versions.json").read_text(encoding="utf-8")),
    )
    versions = {
        canonicalize_name(name): version
        for section in ("packages", "tools")
        for name, version in cast(dict[str, str], receipt[section]).items()
    }
    versions.update(
        {
            canonicalize_name(project["project"]["name"]): project["project"]["version"]
            for _, project in projects
        }
    )
    for path, project in projects:
        pkg_name = canonicalize_name(project["project"]["name"])
        pkg_versions = _closure_versions(receipt, versions, pkg_name)
        is_adapter = path.parent.parent == ROOT / "packages" and path.parent.name not in (
            "artagon-eval-core",
            "artagon-eval-skills",
            "artagon-agent-gen",
        )
        metadata = project["project"]
        for group in (
            project.get("build-system", {}).get("requires", ()),
            metadata.get("dependencies", ()),
        ):
            for raw in group:
                _check_requirement(raw, pkg_versions, development=False)
        for group in metadata.get("optional-dependencies", {}).values():
            for raw in group:
                _check_requirement(
                    raw, pkg_versions, development=False, adapter_optional=is_adapter
                )
        for group_name, group in project.get("dependency-groups", {}).items():
            for raw in group:
                _check_requirement(raw, pkg_versions, development=group_name == "dev")


def test_locked_closures_and_rust_tools_receipt() -> None:
    receipt = cast(
        dict[str, object],
        json.loads((ROOT / "nix/locked-versions.json").read_text(encoding="utf-8")),
    )
    tools = cast(dict[str, str], receipt["tools"])
    for tool in ("rustc", "cargo", "cargo-deny"):
        assert tools.get(tool), f"Missing locked Rust tool pin: {tool}"
    assert Version(tools["rustc"]) >= Version("1.89.0")
    closures = cast(dict[str, dict[str, str]], receipt["closures"])
    skillopt = closures["skillopt"]
    agent_gen = closures["agent_gen"]
    assert Version(skillopt["markdown-it-py"]) == Version("3.0.0")
    assert Version(agent_gen["markdown-it-py"]) >= Version("4.0.0")
    for dep in ("mdurl", "rich", "typer"):
        assert dep in skillopt
        assert dep in agent_gen
    assert "referencing" in agent_gen
    assert Version(agent_gen["typer"]) >= Version("0.26.0")
    assert Version(agent_gen["typer"]) < Version("0.30.0")
    md_dists = [
        dist.version
        for dist in importlib_metadata.distributions()
        if (dist.metadata.get("Name") or "").lower() == "markdown-it-py"
    ]
    assert len(md_dists) <= 1, f"Duplicate markdown-it-py distributions in interpreter: {md_dists}"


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
