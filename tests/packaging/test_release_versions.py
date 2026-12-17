"""Tests for scripts/check_release_versions.py (9-Python baseline + hygiene guards)."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import sys
import tarfile
import zipfile
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol, cast

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
_EVAL_MEMBERS = (
    "artagon-eval-core",
    "artagon-eval-skills",
    "artagon-eval-waza",
    "artagon-eval-dspy",
    "artagon-eval-skillopt",
    "artagon-eval-evoskill",
    "artagon-eval-skillspec",
    "artagon-eval-observability",
)


class _CheckReleaseMod(Protocol):
    def main(self, argv: Sequence[str] | None = None) -> int: ...


def _load_mod() -> _CheckReleaseMod:
    script = REPO_ROOT / "scripts/check_release_versions.py"
    spec = importlib.util.spec_from_file_location("check_release_versions_mod", script)
    assert spec is not None
    assert spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return cast(_CheckReleaseMod, mod)


def _seed_workspace(root: Path, version: str = "0.2.0") -> None:
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "artagon-skills-eval"\nversion = "{version}"\n', encoding="utf-8"
    )
    for member in _EVAL_MEMBERS:
        pkg_dir = root / "packages" / member
        pkg_dir.mkdir(parents=True)
        (pkg_dir / "pyproject.toml").write_text(
            f'[project]\nname = "{member}"\nversion = "{version}"\n', encoding="utf-8"
        )
    for rel in (
        "plugin.json",
        ".claude-plugin/plugin.json",
        ".codex-plugin/plugin.json",
        ".copilot-plugin/plugin.json",
    ):
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps({"version": version}), encoding="utf-8")
    (root / "apm.yml").write_text(f"name: demo\nversion: {version}\n", encoding="utf-8")
    (root / "flake.nix").write_text(f'{{ version = "{version}"; }}\n', encoding="utf-8")


def _write_clean_whl(path: Path, entries: dict[str, bytes]) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)


def _write_clean_tgz(path: Path, entries: dict[str, bytes]) -> None:
    with tarfile.open(path, "w:gz") as tf:
        for name, data in entries.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))


def _seed_dist(root: Path, version: str = "0.2.0") -> Path:
    dist = root / "dist"
    dist.mkdir()
    all_pkgs = ("artagon-skills-eval", *_EVAL_MEMBERS)
    for pkg in all_pkgs:
        norm = pkg.replace("-", "_")
        _write_clean_whl(dist / f"{norm}-{version}-py3-none-any.whl", {f"{norm}/__init__.py": b""})
        _write_clean_tgz(dist / f"{norm}-{version}.tar.gz", {f"{norm}-{version}/README.md": b"ok"})
    _write_clean_tgz(dist / f"schemas-v{version}.tar.gz", {"trace.schema.json": b"{}"})
    _write_checksums(dist)
    return dist


def _write_checksums(dist: Path) -> None:
    lines = []
    for p in sorted(dist.iterdir()):
        if p.is_file() and p.name != "SHA256SUMS":
            digest = hashlib.sha256(p.read_bytes()).hexdigest()
            lines.append(f"{digest}  {p.name}")
    (dist / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_release_versions_9_python_baseline_passes(tmp_path: Path) -> None:
    mod = _load_mod()
    _seed_workspace(tmp_path)
    dist = _seed_dist(tmp_path)
    out = tmp_path / "gh_output.txt"
    rc = mod.main(
        [
            "--mode",
            "versions",
            "--repo-root",
            str(tmp_path),
            "--expected-python-packages",
            "9",
            "--github-ref",
            "refs/tags/v0.2.0",
            "--github-output",
            str(out),
        ]
    )
    assert rc == 0
    assert "version=0.2.0" in out.read_text(encoding="utf-8")

    rc_dist = mod.main(
        [
            "--mode",
            "dist",
            "--repo-root",
            str(tmp_path),
            "--dist-dir",
            str(dist),
            "--expected-python-packages",
            "9",
            "--require-schemas",
            "--require-checksums",
        ]
    )
    assert rc_dist == 0

    if (REPO_ROOT / "plugin.json").is_file() and (
        REPO_ROOT / "packages/artagon-agent-gen/pyproject.toml"
    ).is_file():
        assert (
            mod.main(
                [
                    "--mode",
                    "versions",
                    "--repo-root",
                    str(REPO_ROOT),
                    "--expected-python-packages",
                    "10",
                    "--expect-agent-gen",
                ]
            )
            == 0
        )


def test_release_versions_10_python_packages_with_agent_gen_passes(tmp_path: Path) -> None:
    mod = _load_mod()
    _seed_workspace(tmp_path)
    ag_dir = tmp_path / "packages" / "artagon-agent-gen"
    ag_dir.mkdir(parents=True)
    (ag_dir / "pyproject.toml").write_text(
        '[project]\nname = "artagon-agent-gen"\nversion = "2.1.0"\n',
        encoding="utf-8",
    )
    dist = _seed_dist(tmp_path)
    _write_clean_whl(
        dist / "artagon_agent_gen-2.1.0-py3-none-any.whl",
        {"artagon_agent_gen/__init__.py": b""},
    )
    _write_clean_tgz(
        dist / "artagon_agent_gen-2.1.0.tar.gz",
        {"artagon_agent_gen-2.1.0/README.md": b"ok"},
    )
    _write_checksums(dist)
    out = tmp_path / "gh_out10.txt"
    assert (
        mod.main(
            [
                "--mode",
                "versions",
                "--repo-root",
                str(tmp_path),
                "--expected-python-packages",
                "10",
                "--expect-agent-gen",
                "--github-ref",
                "refs/tags/v0.2.0",
                "--github-output",
                str(out),
            ]
        )
        == 0
    )
    rendered = out.read_text(encoding="utf-8")
    assert "version=0.2.0" in rendered
    assert "agent_gen_version=2.1.0" in rendered
    assert (
        mod.main(
            [
                "--mode",
                "dist",
                "--repo-root",
                str(tmp_path),
                "--dist-dir",
                str(dist),
                "--expected-python-packages",
                "10",
                "--expect-agent-gen",
                "--require-schemas",
                "--require-checksums",
            ]
        )
        == 0
    )


def test_release_versions_rejects_tag_and_manifest_drift(tmp_path: Path) -> None:
    mod = _load_mod()
    _seed_workspace(tmp_path)
    assert (
        mod.main(
            [
                "--mode",
                "versions",
                "--repo-root",
                str(tmp_path),
                "--expected-python-packages",
                "9",
                "--github-ref",
                "refs/tags/v0.9.9",
            ]
        )
        == 2
    )
    (tmp_path / "apm.yml").write_text("name: demo\nversion: 0.9.9\n", encoding="utf-8")
    assert (
        mod.main(
            [
                "--mode",
                "versions",
                "--repo-root",
                str(tmp_path),
                "--expected-python-packages",
                "9",
            ]
        )
        == 2
    )


@pytest.mark.parametrize(
    "bad_entry",
    [
        "artagon_eval_core-0.2.0/eval.holdout.yaml",
        "artagon_eval_core-0.2.0/target/debug/bin",
        "artagon_eval_core-0.2.0/.agents/skills/foo/SKILL.md",
    ],
)
def test_release_dist_rejects_holdout_target_and_dev_skills(tmp_path: Path, bad_entry: str) -> None:
    mod = _load_mod()
    _seed_workspace(tmp_path)
    dist = _seed_dist(tmp_path)
    _write_clean_tgz(dist / "artagon_eval_core-0.2.0.tar.gz", {bad_entry: b"bad"})
    _write_checksums(dist)
    rc = mod.main(
        [
            "--mode",
            "dist",
            "--repo-root",
            str(tmp_path),
            "--dist-dir",
            str(dist),
            "--expected-python-packages",
            "9",
            "--require-schemas",
            "--require-checksums",
        ]
    )
    assert rc == 2


def test_release_dist_rejects_symlink_in_tarball_and_tampered_checksum(tmp_path: Path) -> None:
    mod = _load_mod()
    _seed_workspace(tmp_path)
    dist = _seed_dist(tmp_path)
    sdist = dist / "artagon_eval_core-0.2.0.tar.gz"
    with tarfile.open(sdist, "w:gz") as tf:
        sym = tarfile.TarInfo(name="artagon_eval_core-0.2.0/escape")
        sym.type = tarfile.SYMTYPE
        sym.linkname = "/etc/passwd"
        tf.addfile(sym)
    _write_checksums(dist)
    assert (
        mod.main(
            [
                "--mode",
                "dist",
                "--repo-root",
                str(tmp_path),
                "--dist-dir",
                str(dist),
                "--expected-python-packages",
                "9",
                "--require-schemas",
                "--require-checksums",
            ]
        )
        == 2
    )

    _write_clean_tgz(sdist, {"artagon_eval_core-0.2.0/README.md": b"clean"})
    # Leave stale SHA256SUMS to prove checksum verification fails closed.
    assert (
        mod.main(
            [
                "--mode",
                "dist",
                "--repo-root",
                str(tmp_path),
                "--dist-dir",
                str(dist),
                "--expected-python-packages",
                "9",
                "--require-schemas",
                "--require-checksums",
            ]
        )
        == 2
    )


def test_release_versions_10_python_plus_2_rust_tarballs_and_hygiene(tmp_path: Path) -> None:
    mod = _load_mod()
    _seed_workspace(tmp_path)
    ag_dir = tmp_path / "packages" / "artagon-agent-gen"
    ag_dir.mkdir(parents=True)
    (ag_dir / "pyproject.toml").write_text(
        '[project]\nname = "artagon-agent-gen"\nversion = "2.1.0"\n',
        encoding="utf-8",
    )
    rust_dir = tmp_path / "rust" / "agent-gen-hooks-rs"
    rust_dir.mkdir(parents=True)
    (rust_dir / "Cargo.toml").write_text(
        '[workspace.package]\nversion = "0.1.0"\n',
        encoding="utf-8",
    )
    dist = _seed_dist(tmp_path)
    _write_clean_whl(
        dist / "artagon_agent_gen-2.1.0-py3-none-any.whl",
        {"artagon_agent_gen/__init__.py": b""},
    )
    _write_clean_tgz(
        dist / "artagon_agent_gen-2.1.0.tar.gz",
        {"artagon_agent_gen-2.1.0/README.md": b"ok"},
    )
    for target in ("x86_64-unknown-linux-gnu", "aarch64-apple-darwin"):
        _write_clean_tgz(
            dist / f"agent-gen-hooks-0.1.0-{target}.tar.gz",
            {
                "bin/agent-gen-hooks": b"ELF",
                "bin/agent-gen-hook-dispatch": b"ELF",
            },
        )
    _write_checksums(dist)

    out = tmp_path / "gh_polyglot.txt"
    assert (
        mod.main(
            [
                "--mode",
                "versions",
                "--repo-root",
                str(tmp_path),
                "--expected-python-packages",
                "10",
                "--expect-agent-gen",
                "--expect-rust-tarballs",
                "--github-ref",
                "refs/tags/v0.2.0",
                "--github-output",
                str(out),
            ]
        )
        == 0
    )
    rendered = out.read_text(encoding="utf-8")
    assert "rust_hooks_version=0.1.0" in rendered
    assert (
        mod.main(
            [
                "--mode",
                "dist",
                "--repo-root",
                str(tmp_path),
                "--dist-dir",
                str(dist),
                "--expected-python-packages",
                "10",
                "--expect-agent-gen",
                "--expect-rust-tarballs",
                "--require-schemas",
                "--require-checksums",
            ]
        )
        == 0
    )

    # Corrupt one Rust tarball with a forbidden `target/` segment -> fails closed.
    bad_rust = dist / "agent-gen-hooks-0.1.0-x86_64-unknown-linux-gnu.tar.gz"
    _write_clean_tgz(bad_rust, {"target/release/agent-gen-hooks": b"bad"})
    _write_checksums(dist)
    assert (
        mod.main(
            [
                "--mode",
                "dist",
                "--repo-root",
                str(tmp_path),
                "--dist-dir",
                str(dist),
                "--expected-python-packages",
                "10",
                "--expect-agent-gen",
                "--expect-rust-tarballs",
                "--require-schemas",
                "--require-checksums",
            ]
        )
        == 2
    )


def test_intermediate_pre_220_tag_refusal_and_release_codex_rules_gate(tmp_path: Path) -> None:
    """Intermediate <2.2.0 agent-gen tags and missing verify-codex-rules release gates fail closed."""
    mod = _load_mod()
    _seed_workspace(tmp_path, "0.2.0")
    ag_dir = tmp_path / "packages" / "artagon-agent-gen"
    ag_dir.mkdir(parents=True)
    (ag_dir / "pyproject.toml").write_text(
        '[project]\nname = "artagon-agent-gen"\nversion = "2.1.0"\n', encoding="utf-8"
    )
    rules_dir = tmp_path / "authoring" / "rules"
    rules_dir.mkdir(parents=True)
    (rules_dir / "bundle.yaml").write_text('schema_version: "rule-gen/v2"\n', encoding="utf-8")

    # Intermediate 2.1.0 tag with authoring/rules/ present MUST be refused (exit 2).
    assert (
        mod.main(
            [
                "--mode",
                "versions",
                "--repo-root",
                str(tmp_path),
                "--expected-python-packages",
                "10",
                "--expect-agent-gen",
                "--github-ref",
                "refs/tags/v0.2.0",
            ]
        )
        == 2
    )

    # Bumping to 2.2.0 without flake.nix + release.yml gate STILL fails closed.
    (ag_dir / "pyproject.toml").write_text(
        '[project]\nname = "artagon-agent-gen"\nversion = "2.2.0"\n', encoding="utf-8"
    )
    (tmp_path / "flake.nix").write_text('{ version = "0.2.0"; version = "2.2.0"; }\n', "utf-8")
    rel_yml = tmp_path / ".github" / "workflows" / "release.yml"
    rel_yml.parent.mkdir(parents=True)
    rel_yml.write_text("jobs:\n  publish:\n    needs: [assemble]\n", encoding="utf-8")
    assert (
        mod.main(
            [
                "--mode",
                "versions",
                "--repo-root",
                str(tmp_path),
                "--expected-python-packages",
                "10",
                "--expect-agent-gen",
            ]
        )
        == 2
    )

    # Real checkout release.yml and locked-versions.json agree on 2.2.0 + pinned Codex SHA-256.
    locked = cast(
        dict[str, object],
        json.loads((REPO_ROOT / "nix/locked-versions.json").read_text(encoding="utf-8")),
    )
    codex_pin = cast(dict[str, str], locked["codex_release"])
    assert len(codex_pin["sha256"]) == 64
    assert codex_pin["tag"].startswith("rust-v")
    live_release_path = REPO_ROOT / ".github/workflows/release.yml"
    if not live_release_path.is_file():
        # Inside ADR-0006 Nix offline sandbox, .github/ and .git/ are intentionally excluded.
        assert not (REPO_ROOT / ".git").exists()
        return
    live_release = live_release_path.read_text(encoding="utf-8")
    assert "prepare-codex-rules-inputs:" in live_release
    assert "verify-codex-rules:" in live_release
    assert "unshare --net" in live_release
    assert "--no-index" in live_release
    assert "--require-hashes" in live_release
    assert "--no-deps" in live_release
    assert codex_pin["sha256"] in live_release
    assert codex_pin["tag"] in live_release
    assert codex_pin["binary"] in live_release
    assert (
        mod.main(
            [
                "--mode",
                "versions",
                "--repo-root",
                str(REPO_ROOT),
                "--expected-python-packages",
                "10",
                "--expect-agent-gen",
                "--expect-rust-tarballs",
            ]
        )
        == 0
    )

    # A-1 / S-4 / A-9 mutation tests against structural workflow parser (copied into tmp_path).
    mut_root = tmp_path / "mut-release"
    mut_root.mkdir()
    _seed_workspace(mut_root, "0.2.0")
    mut_ag = mut_root / "packages" / "artagon-agent-gen"
    mut_ag.mkdir(parents=True)
    (mut_ag / "pyproject.toml").write_text(
        '[project]\nname = "artagon-agent-gen"\nversion = "2.2.0"\n', encoding="utf-8"
    )
    (mut_root / "flake.nix").write_text('{ version = "0.2.0"; version = "2.2.0"; }\n', "utf-8")
    (mut_root / "authoring" / "rules").mkdir(parents=True)
    (mut_root / "authoring" / "rules" / "bundle.yaml").write_text(
        'schema_version: "rule-gen/v2"\n', "utf-8"
    )
    (mut_root / "nix").mkdir()
    (mut_root / "nix" / "locked-versions.json").write_text(
        (REPO_ROOT / "nix/locked-versions.json").read_text(encoding="utf-8"), encoding="utf-8"
    )
    mut_rel = mut_root / ".github" / "workflows" / "release.yml"
    mut_rel.parent.mkdir(parents=True)
    mut_rel.write_text(live_release, encoding="utf-8")
    mut_argv = [
        "--mode",
        "versions",
        "--repo-root",
        str(mut_root),
        "--expected-python-packages",
        "10",
        "--expect-agent-gen",
    ]
    assert mod.main(mut_argv) == 0

    mutations = (
        # Commenting out verify-codex-rules from publish.needs must fail closed even if name stays in comment.
        live_release.replace(
            "needs: [build-python, assemble, verify-python-consumers, verify-consumers, verify-codex-rules]",
            "needs: [build-python, assemble, verify-python-consumers, verify-consumers] # verify-codex-rules",
        ),
        # Removing positive check while keeping negative control must fail closed.
        live_release.replace('PATH="$INPUTS_ABS/bin:/usr/bin:/bin"', "# positive removed"),
        # Removing failed_missing assertion from negative control must fail closed.
        live_release.replace("failed_missing", "any_error"),
        # Introducing curl inside verify-codex-rules must fail closed.
        live_release.replace('"$INPUTS_ABS/bin/codex" --version', "curl -fsSL https://example.com"),
        # Drifting CODEX_ASSET_SHA256 from locked-versions.json must fail closed.
        live_release.replace(codex_pin["sha256"], "0" * 64),
    )
    for mutated_yml in mutations:
        assert mutated_yml != live_release
        mut_rel.write_text(mutated_yml, encoding="utf-8")
        assert mod.main(mut_argv) == 2


def test_r2_council_release_workflow_predicates_and_step_mutations(tmp_path: Path) -> None:
    """Cover R2-01 (live CLI JSON negative/positive predicates) and R2-10 (step/condition guards)."""
    import re
    import subprocess

    live_release_path = REPO_ROOT / ".github/workflows/release.yml"
    if not live_release_path.is_file():
        assert not (REPO_ROOT / ".git").exists()
        return
    live_release = live_release_path.read_text(encoding="utf-8")
    mod = _load_mod()

    # 1) Step-level and publish-condition mutations must fail closed (exit 2).
    mut_root = tmp_path / "mut-r2"
    mut_root.mkdir()
    _seed_workspace(mut_root, "0.2.0")
    mut_ag = mut_root / "packages" / "artagon-agent-gen"
    mut_ag.mkdir(parents=True)
    (mut_ag / "pyproject.toml").write_text(
        '[project]\nname = "artagon-agent-gen"\nversion = "2.2.0"\n', encoding="utf-8"
    )
    (mut_root / "flake.nix").write_text('{ version = "0.2.0"; version = "2.2.0"; }\n', "utf-8")
    (mut_root / "authoring" / "rules").mkdir(parents=True)
    (mut_root / "authoring" / "rules" / "bundle.yaml").write_text(
        'schema_version: "rule-gen/v2"\n', "utf-8"
    )
    (mut_root / "nix").mkdir()
    (mut_root / "nix" / "locked-versions.json").write_text(
        (REPO_ROOT / "nix/locked-versions.json").read_text(encoding="utf-8"), encoding="utf-8"
    )
    mut_rel = mut_root / ".github" / "workflows" / "release.yml"
    mut_rel.parent.mkdir(parents=True)
    mut_argv = [
        "--mode",
        "versions",
        "--repo-root",
        str(mut_root),
        "--expected-python-packages",
        "10",
        "--expect-agent-gen",
    ]
    step_mutations = (
        live_release.replace(
            "      - name: Verify candidate wheel and workspace rules strictly offline (unshare --net)\n",
            "      - name: Verify candidate wheel and workspace rules strictly offline (unshare --net)\n        if: false\n",
        ),
        live_release.replace(
            "  verify-codex-rules:\n",
            "  verify-codex-rules:\n    continue-on-error: true\n",
        ),
        live_release.replace(
            "    if: startsWith(github.ref, 'refs/tags/v')",
            "    if: always() && startsWith(github.ref, 'refs/tags/v')",
        ),
        live_release.replace("          sudo unshare --net -- env -i", "          env -i"),
        live_release.replace("rc == 5", "rc != 0"),
    )
    for mutated_yml in step_mutations:
        assert mutated_yml != live_release
        mut_rel.write_text(mutated_yml, encoding="utf-8")
        assert mod.main(mut_argv) == 2

    # Missing release.yml inside a git checkout must fail closed.
    mut_rel.unlink()
    (mut_root / ".git").mkdir()
    assert mod.main(mut_argv) == 2

    # 2) Execute the EXACT negative-control Python assertion from release.yml against real CLI JSON.
    neg_match = re.search(
        r'"\$PYTHON_BIN"\s+-c\s+"(import json, sys; rc=int.*?)"\s+\\', live_release
    )
    assert neg_match is not None
    neg_expr = neg_match.group(1).replace('\\"', '"')
    real_neg = subprocess.run(
        [
            sys.executable,
            "-m",
            "artagon_agent_gen.cli",
            "rules",
            "check",
            "authoring/rules/bundle.yaml",
            "--policy",
            "authoring/rules/policy.yaml",
            "--layout",
            "workspace",
            "--codex-engine",
            "--require-codex",
            "--format",
            "json",
        ],
        cwd=REPO_ROOT,
        env={"PATH": ""},
        capture_output=True,
        text=True,
        check=False,
    )
    assert real_neg.returncode == 5
    check_neg = subprocess.run(
        [sys.executable, "-c", neg_expr, str(real_neg.returncode), real_neg.stdout],
        capture_output=True,
        text=True,
        check=False,
    )
    assert check_neg.returncode == 0, check_neg.stderr
    bad_neg = subprocess.run(
        [sys.executable, "-c", neg_expr, "1", real_neg.stdout],
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad_neg.returncode != 0

    # 3) Execute the EXACT positive-control Python assertion against valid & invalid JSON.
    pos_match = re.search(
        r'"\$PYTHON_BIN"\s+-c\s+"(import json, sys; p=json\.loads.*?)"\s+\\', live_release
    )
    assert pos_match is not None
    pos_expr = pos_match.group(1).replace('\\"', '"')
    good_pos_json = json.dumps(
        {
            "ok": True,
            "drift": {"has_drift": False},
            "codex_engine": {"status": "passed", "checked_vectors": 23},
        }
    )
    bad_pos_json = json.dumps(
        {
            "ok": True,
            "drift": {"has_drift": False},
            "codex_engine": {"status": "skipped_absent", "checked_vectors": 0},
        }
    )
    assert (
        subprocess.run([sys.executable, "-c", pos_expr, good_pos_json], check=False).returncode == 0
    )
    assert (
        subprocess.run([sys.executable, "-c", pos_expr, bad_pos_json], check=False).returncode != 0
    )
