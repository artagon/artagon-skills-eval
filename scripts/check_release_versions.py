"""Validate workspace version groups, release archives, hygiene, and SHA256SUMS."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import sys
import tarfile
import tomllib
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Final, NoReturn, cast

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
    pkg = cast(dict[str, object], ws.get("package", {}))
    return _check_semver(str(pkg.get("version", "")), str(cargo_toml))


def _check_manifests_and_flake(repo_root: Path, eval_version: str) -> None:
    for rel in _PLUGIN_MANIFESTS:
        manifest = repo_root / rel
        if not manifest.is_file():
            _fail(f"Missing manifest: {rel}")
        loaded = cast(dict[str, object], json.loads(manifest.read_text(encoding="utf-8")))
        if str(loaded.get("version", "")) != eval_version:
            _fail(f"Version mismatch in {rel}: {loaded.get('version')!r}")
    apm = repo_root / "apm.yml"
    apm_re = r"(?m)^version:\s*" + re.escape(eval_version) + r"\s*$"
    if not apm.is_file() or not re.search(apm_re, apm.read_text(encoding="utf-8")):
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


def _check_rules_release_gate(repo_root: Path, agent_gen_version: str | None) -> None:
    if agent_gen_version is None or not (repo_root / "authoring/rules/bundle.yaml").is_file():
        return
    if tuple(int(p) for p in agent_gen_version.split(".")) < (2, 2, 0):
        _fail(f"Intermediate agent-gen {agent_gen_version} < 2.2.0 forbidden with authoring/rules/")
    if f'version = "{agent_gen_version}"' not in (repo_root / "flake.nix").read_text("utf-8"):
        _fail(f"flake.nix missing agent-gen version {agent_gen_version}")
    rel_yml = repo_root / ".github/workflows/release.yml"
    if rel_yml.is_file():
        txt = rel_yml.read_text(encoding="utf-8")
        if "verify-codex-rules" not in txt or "--codex-engine --require-codex" not in txt:
            _fail("release.yml missing verify-codex-rules offline gate with --require-codex")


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
    _check_rules_release_gate(root, agent_gen_version)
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
        for member in tf.getmembers():
            if member.issym() or member.islnk():
                _fail(f"Link entry forbidden in {path.name}: {member.name}")
            _check_archive_member_path(path.name, member.name, is_sdist=is_sdist)


def _expected_dist_files(
    inv: VersionInventory, *, require_schemas: bool, expect_rust_tarballs: bool
) -> set[str]:
    expected: set[str] = set()
    py_items = [(pkg, inv.eval_version) for pkg in inv.eval_packages]
    if inv.agent_gen_version is not None:
        py_items.append((_AGENT_GEN_PKG, inv.agent_gen_version))
    for pkg, ver in py_items:
        norm = _norm_dist(pkg)
        expected.add(f"{norm}-{ver}-py3-none-any.whl")
        expected.add(f"{norm}-{ver}.tar.gz")
    if require_schemas:
        expected.add(f"schemas-v{inv.eval_version}.tar.gz")
    if expect_rust_tarballs and inv.rust_hooks_version is not None:
        for target in _RUST_TARGETS:
            expected.add(f"agent-gen-hooks-{inv.rust_hooks_version}-{target}.tar.gz")
    return expected


def _parse_checksums(sums_path: Path) -> dict[str, str]:
    recorded: dict[str, str] = {}
    for raw in sums_path.read_text(encoding="utf-8").splitlines():
        if not raw.strip():
            continue
        parts = raw.split(maxsplit=1)
        if len(parts) != 2:
            _fail(f"Malformed SHA256SUMS line: {raw!r}")
        digest, fname = parts[0].strip(), parts[1].strip().lstrip("*")
        if fname in recorded:
            _fail(f"Duplicate SHA256SUMS entry: {fname}")
        recorded[fname] = digest
    return recorded


def _verify_checksums(dist_dir: Path, expected_files: set[str]) -> None:
    sums_path = dist_dir / "SHA256SUMS"
    if not sums_path.is_file():
        _fail("Missing SHA256SUMS")
    recorded = _parse_checksums(sums_path)
    if set(recorded) != expected_files:
        _fail(f"SHA256SUMS inventory mismatch: {sorted(set(recorded) ^ expected_files)}")
    for fname, expected_digest in recorded.items():
        actual = hashlib.sha256((dist_dir / fname).read_bytes()).hexdigest()
        if actual != expected_digest:
            _fail(f"SHA256 mismatch for {fname}")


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
        _verify_checksums(cfg.dist_dir, expected)


def _write_github_output(output_path: Path, inv: VersionInventory) -> None:
    lines = [f"version={inv.eval_version}"]
    if inv.agent_gen_version is not None:
        lines.append(f"agent_gen_version={inv.agent_gen_version}")
    if inv.rust_hooks_version is not None:
        lines.append(f"rust_hooks_version={inv.rust_hooks_version}")
    with output_path.open("a", encoding="utf-8") as handle:
        _ = handle.write("\n".join(lines) + "\n")


def _parse_args(argv: Sequence[str] | None) -> _CliArgs:
    p = argparse.ArgumentParser(description="Validate polyglot release versions and dists.")
    for flag in ("--expect-agent-gen", "--expect-rust-tarballs", "--require-schemas"):
        _ = p.add_argument(flag, action="store_true")
    _ = p.add_argument("--require-checksums", action="store_true")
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
