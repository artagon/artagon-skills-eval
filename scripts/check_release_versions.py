"""Validate workspace version groups, release archives, hygiene, and SHA256SUMS."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import stat
import sys
import tarfile
import tomllib
import zipfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Final, NoReturn, Protocol, cast


class _WorkflowValidator(Protocol):
    def validate_rules_release_gate(
        self, repo_root: Path, agent_gen_version: str | None, fail: Callable[[str], NoReturn]
    ) -> None: ...
    def verify_dist_checksums(
        self, dist_dir: Path, expected_files: set[str], fail: Callable[[str], NoReturn]
    ) -> None: ...


def _load_workflow_validator() -> _WorkflowValidator:
    helper = Path(__file__).resolve().with_name("_check_release_workflow.py")
    spec = importlib.util.spec_from_file_location("_check_release_workflow", helper)
    if spec is None or spec.loader is None:
        _fail(f"Missing workflow validator helper: {helper}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return cast(_WorkflowValidator, mod)


_SEMVER_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
_PLUGIN_MANIFESTS: Final[tuple[str, ...]] = (
    "plugin.json",
    ".claude-plugin/plugin.json",
    ".codex-plugin/plugin.json",
    ".copilot-plugin/plugin.json",
)
_RUST_TARGETS: Final[tuple[str, ...]] = ("x86_64-unknown-linux-gnu", "aarch64-apple-darwin")
_AGENT_GEN_PKG: Final[str] = "artagon-agent-gen"


class ReleaseCheckError(ValueError):
    """Fail-closed release version or archive hygiene error."""


def _fail(message: str) -> NoReturn:
    raise ReleaseCheckError(message)


@dataclass(frozen=True, slots=True)
class VersionInventory:
    eval_version: str
    eval_packages: tuple[str, ...]
    agent_gen_version: str | None
    rust_hooks_version: str | None


class _CliArgs(argparse.Namespace):
    mode: str
    repo_root: Path
    dist_dir: Path
    expected_python_packages: int
    expect_agent_gen: bool
    expect_rust_tarballs: bool
    require_schemas: bool
    require_checksums: bool
    github_ref: str
    github_output: Path | None


def _norm_dist(name: str) -> str:
    return re.sub(r"[-_.]+", "_", name).lower()


def _check_semver(value: str, label: str) -> str:
    if not _SEMVER_RE.fullmatch(value):
        _fail(f"{label} must be numeric X.Y.Z, got {value!r}")
    return value


def _read_toml_project(path: Path) -> tuple[str, str]:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    project = cast(dict[str, object], data.get("project", {}))
    name = str(project.get("name", ""))
    version = _check_semver(str(project.get("version", "")), str(path))
    if not name:
        _fail(f"Missing project.name in {path}")
    return name, version


def _read_rust_workspace_version(repo_root: Path) -> str:
    cargo_toml = repo_root / "rust/agent-gen-hooks-rs/Cargo.toml"
    if not cargo_toml.is_file():
        _fail(f"Missing Rust workspace manifest: {cargo_toml}")
    ws = cast(dict[str, object], tomllib.loads(cargo_toml.read_text("utf-8")).get("workspace", {}))
    return _check_semver(
        str(cast(dict[str, object], ws.get("package", {})).get("version", "")), str(cargo_toml)
    )


def _check_manifests_and_flake(repo_root: Path, eval_version: str) -> None:
    for rel in _PLUGIN_MANIFESTS:
        manifest = repo_root / rel
        if not manifest.is_file():
            _fail(f"Missing manifest: {rel}")
        loaded = cast(dict[str, object], json.loads(manifest.read_text(encoding="utf-8")))
        if str(loaded.get("version", "")) != eval_version:
            _fail(f"Version mismatch in {rel}: {loaded.get('version')!r}")
    apm = repo_root / "apm.yml"
    if not apm.is_file() or not re.search(
        rf"(?m)^version:\s*{re.escape(eval_version)}\s*$", apm.read_text("utf-8")
    ):
        _fail("Version mismatch or missing apm.yml")
    flake = repo_root / "flake.nix"
    if not flake.is_file() or f'version = "{eval_version}"' not in flake.read_text("utf-8"):
        _fail("Version mismatch or missing flake.nix")


def _collect_workspace_packages(repo_root: Path) -> tuple[str, list[str], str | None]:
    root_name, eval_version = _read_toml_project(repo_root / "pyproject.toml")
    eval_pkgs: list[str] = [root_name]
    agent_gen_version: str | None = None
    for toml_path in sorted((repo_root / "packages").glob("*/pyproject.toml")):
        name, ver = _read_toml_project(toml_path)
        if name == _AGENT_GEN_PKG:
            agent_gen_version = ver
            continue
        if ver != eval_version:
            _fail(f"Version mismatch in {toml_path}: {ver} != {eval_version}")
        eval_pkgs.append(name)
    return eval_version, eval_pkgs, agent_gen_version


def validate_versions(cfg: _CliArgs) -> VersionInventory:
    """Validate version consistency across eval, optional agent-gen, and Rust groups."""
    root = cfg.repo_root.resolve()
    eval_version, eval_pkgs, agent_gen_version = _collect_workspace_packages(root)
    if cfg.expect_agent_gen and agent_gen_version is None:
        _fail(f"Expected workspace member {_AGENT_GEN_PKG} is missing")
    if not cfg.expect_agent_gen and agent_gen_version is not None:
        _fail(f"Unexpected workspace member {_AGENT_GEN_PKG} in baseline check")
    total_py = len(eval_pkgs) + (1 if agent_gen_version is not None else 0)
    if total_py != cfg.expected_python_packages:
        _fail(f"Expected {cfg.expected_python_packages} Python packages, found {total_py}")
    _check_manifests_and_flake(root, eval_version)
    _load_workflow_validator().validate_rules_release_gate(root, agent_gen_version, _fail)
    if cfg.github_ref.startswith("refs/tags/") and cfg.github_ref != f"refs/tags/v{eval_version}":
        _fail(f"Tag {cfg.github_ref!r} does not match eval version v{eval_version}")
    rust_ver = _read_rust_workspace_version(root) if cfg.expect_rust_tarballs else None
    return VersionInventory(eval_version, tuple(sorted(eval_pkgs)), agent_gen_version, rust_ver)


def _is_holdout_part(part: str) -> bool:
    return part == "holdouts" or ".holdout." in f".{part}." or "-holdout-" in f"-{part}-"


def _check_archive_member_path(archive_name: str, member: str, *, is_sdist: bool) -> None:
    posix = PurePosixPath(member)
    parts = [part.casefold() for part in posix.parts]
    if "target" in parts:
        _fail(f"Forbidden target/ segment in {archive_name}: {member}")
    lowered = member.casefold()
    if any(_is_holdout_part(p) for p in parts) or (
        "holdout" in lowered and not lowered.endswith(".py")
    ):
        _fail(f"Holdout path found in {archive_name}: {member}")
    if is_sdist and posix.parts[1:3] in ((".agents", "skills"), (".claude", "skills")):
        _fail(f"Developer skills found in {archive_name}: {member}")


def _audit_archive(path: Path, *, is_sdist: bool) -> None:
    if path.suffix == ".whl":
        with zipfile.ZipFile(path) as zf:
            for info in zf.infolist():
                if stat.S_ISLNK(info.external_attr >> 16):
                    _fail(f"Symlink entry forbidden in {path.name}: {info.filename}")
                _check_archive_member_path(path.name, info.filename, is_sdist=False)
        return
    with tarfile.open(path) as tf:
        for m in tf.getmembers():
            if m.issym() or m.islnk():
                _fail(f"Link entry forbidden in {path.name}: {m.name}")
            _check_archive_member_path(path.name, m.name, is_sdist=is_sdist)


def _expected_dist_files(
    inv: VersionInventory, *, require_schemas: bool, expect_rust_tarballs: bool
) -> set[str]:
    py_items = [(pkg, inv.eval_version) for pkg in inv.eval_packages]
    if inv.agent_gen_version is not None:
        py_items.append((_AGENT_GEN_PKG, inv.agent_gen_version))
    expected = {
        f"{_norm_dist(pkg)}-{ver}{ext}"
        for pkg, ver in py_items
        for ext in ("-py3-none-any.whl", ".tar.gz")
    }
    if require_schemas:
        expected.add(f"schemas-v{inv.eval_version}.tar.gz")
    if expect_rust_tarballs and inv.rust_hooks_version is not None:
        expected.update(
            f"agent-gen-hooks-{inv.rust_hooks_version}-{t}.tar.gz" for t in _RUST_TARGETS
        )
    return expected


def validate_dist(inv: VersionInventory, cfg: _CliArgs) -> None:
    """Verify exact dist archive inventory, archive hygiene, and SHA256SUMS."""
    if not cfg.dist_dir.is_dir():
        _fail(f"Missing dist directory: {cfg.dist_dir}")
    expected = _expected_dist_files(
        inv, require_schemas=cfg.require_schemas, expect_rust_tarballs=cfg.expect_rust_tarballs
    )
    actual = {p.name for p in cfg.dist_dir.iterdir() if p.is_file() and p.name != "SHA256SUMS"}
    if actual != expected:
        _fail(
            f"Dist mismatch (missing={sorted(expected - actual)}, extra={sorted(actual - expected)})"
        )
    for name in sorted(expected):
        is_sdist = name.endswith(".tar.gz") and not name.startswith(
            ("schemas-v", "agent-gen-hooks-")
        )
        _audit_archive(cfg.dist_dir / name, is_sdist=is_sdist)
    if cfg.require_checksums:
        _load_workflow_validator().verify_dist_checksums(cfg.dist_dir, expected, _fail)


def _write_github_output(output_path: Path, inv: VersionInventory) -> None:
    lines = [
        f"version={inv.eval_version}",
        *([] if inv.agent_gen_version is None else [f"agent_gen_version={inv.agent_gen_version}"]),
        *(
            []
            if inv.rust_hooks_version is None
            else [f"rust_hooks_version={inv.rust_hooks_version}"]
        ),
    ]
    with output_path.open("a", encoding="utf-8") as handle:
        _ = handle.write("\n".join(lines) + "\n")


def _parse_args(argv: Sequence[str] | None) -> _CliArgs:
    p = argparse.ArgumentParser(description="Validate polyglot release versions and dists.")
    for flag in (
        "--expect-agent-gen",
        "--expect-rust-tarballs",
        "--require-schemas",
        "--require-checksums",
    ):
        _ = p.add_argument(flag, action="store_true")
    _ = p.add_argument("--mode", choices=("versions", "dist"), required=True)
    _ = p.add_argument("--repo-root", type=Path, default=Path())
    _ = p.add_argument("--dist-dir", type=Path, default=Path("dist"))
    _ = p.add_argument("--expected-python-packages", type=int, default=9)
    _ = p.add_argument("--github-ref", default=os.environ.get("GITHUB_REF", ""))
    _ = p.add_argument("--github-output", type=Path, default=None)
    return p.parse_args(argv, namespace=_CliArgs())


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        inv = validate_versions(args)
        if args.mode == "dist":
            validate_dist(inv, args)
        if args.github_output is not None:
            _write_github_output(args.github_output, inv)
    except (OSError, ValueError, tarfile.TarError, zipfile.BadZipFile) as exc:
        _ = sys.stderr.write(f"FAIL check_release_versions: {exc}\n")
        return 2
    ag, rs = inv.agent_gen_version or "none", inv.rust_hooks_version or "none"
    _ = sys.stdout.write(
        f"OK check_release_versions ({args.mode}): eval={inv.eval_version} agent_gen={ag} rust={rs}\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
