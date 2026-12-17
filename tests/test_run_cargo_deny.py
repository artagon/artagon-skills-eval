"""Unit tests for scripts/run_cargo_deny.py version-aware 4-graph runner."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol, cast

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


class _GraphResult(Protocol):
    graph: str
    argv: tuple[str, ...]
    returncode: int


class _Receipt(Protocol):
    ok: bool
    error: str | None
    results: tuple[_GraphResult, ...]


class _RunCargoDenyModule(Protocol):
    CargoDenyRunConfig: type[object]

    def parse_cargo_deny_version(self, output: str) -> tuple[int, int, int] | None: ...
    def build_graph_argv(
        self,
        config: object,
        version: tuple[int, int, int],
        feature_args: Sequence[str],
    ) -> tuple[str, ...]: ...
    def run_cargo_deny(
        self,
        config: object,
        *,
        runner: object,
    ) -> _Receipt: ...


def _load_module() -> _RunCargoDenyModule:
    script = REPO_ROOT / "scripts/run_cargo_deny.py"
    spec = importlib.util.spec_from_file_location("run_cargo_deny_mod", script)
    assert spec is not None
    assert spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return cast(_RunCargoDenyModule, mod)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("cargo-deny 0.19.6", (0, 19, 6)),
        ("cargo-deny 0.22.3", (0, 22, 3)),
        ("cargo-deny 0.20.0-rc.1", (0, 20, 0)),
        ("cargo-deny 0.18.9", None),
        ("not-cargo-deny", None),
        ("", None),
    ],
)
def test_parse_cargo_deny_version(raw: str, expected: tuple[int, int, int] | None) -> None:
    mod = _load_module()
    assert mod.parse_cargo_deny_version(raw) == expected


def test_build_graph_argv_version_flag_placement_and_no_package_flag(tmp_path: Path) -> None:
    mod = _load_module()
    manifest = tmp_path / "Cargo.toml"
    policy = tmp_path / "deny.toml"
    cfg_offline = mod.CargoDenyRunConfig(manifest, policy, "offline")
    cfg_online = mod.CargoDenyRunConfig(manifest, policy, "online")

    v19 = mod.build_graph_argv(cfg_offline, (0, 19, 6), ("--features", "hook-ipc/client-http"))
    assert v19[1:5] == ("--manifest-path", str(manifest), "--offline", "--locked")
    assert v19[5:7] == ("--features", "hook-ipc/client-http")
    assert v19[7:10] == ("check", "--config", str(policy))
    assert v19[10:] == ("bans", "licenses", "sources")
    assert "-p" not in v19
    assert "--package" not in v19

    v22 = mod.build_graph_argv(cfg_online, (0, 22, 3), ("--all-features",))
    assert v22[1:4] == ("--manifest-path", str(manifest), "--locked")
    assert "--offline" not in v22
    assert v22[4:8] == ("--all-features", "--config", str(policy), "check")
    assert v22[8:] == ("advisories", "bans", "licenses", "sources")
    assert "-p" not in v22
    assert "--package" not in v22


@pytest.mark.parametrize("version_banner", ["cargo-deny 0.19.6", "cargo-deny 0.22.3"])
def test_run_cargo_deny_executes_all_four_graphs(tmp_path: Path, version_banner: str) -> None:
    mod = _load_module()
    manifest = tmp_path / "Cargo.toml"
    policy = tmp_path / "deny.toml"
    manifest.write_text("[workspace]\n", encoding="utf-8")
    policy.write_text("[licenses]\n", encoding="utf-8")

    seen: list[tuple[str, ...]] = []

    def fake_runner(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        cmd = tuple(argv)
        seen.append(cmd)
        if cmd[-1] == "--version":
            return subprocess.CompletedProcess(
                list(cmd), 0, stdout=f"{version_banner}\n", stderr=""
            )
        return subprocess.CompletedProcess(list(cmd), 0, stdout="ok\n", stderr="")

    cfg = mod.CargoDenyRunConfig(manifest, policy, "offline")
    receipt = mod.run_cargo_deny(cfg, runner=fake_runner)
    assert receipt.ok is True
    assert tuple(r.graph for r in receipt.results) == (
        "default",
        "hook-ipc/client-http",
        "hook-server/otlp",
        "all-features",
    )
    assert len(seen) == 5
    for cmd in seen[1:]:
        assert "-p" not in cmd
        assert "--offline" in cmd
        assert "--locked" in cmd


def test_run_cargo_deny_fails_closed_on_unsupported_version_or_graph_error(tmp_path: Path) -> None:
    mod = _load_module()
    manifest = tmp_path / "Cargo.toml"
    policy = tmp_path / "deny.toml"
    manifest.write_text("[workspace]\n", encoding="utf-8")
    policy.write_text("[licenses]\n", encoding="utf-8")

    def old_ver(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(list(argv), 0, stdout="cargo-deny 0.17.0\n", stderr="")

    cfg = mod.CargoDenyRunConfig(manifest, policy, "online")
    bad_ver = mod.run_cargo_deny(cfg, runner=old_ver)
    assert bad_ver.ok is False
    assert "unsupported" in str(bad_ver.error)

    def failing_graph(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        if argv[-1] == "--version":
            return subprocess.CompletedProcess(
                list(argv), 0, stdout="cargo-deny 0.19.6\n", stderr=""
            )
        rc = 1 if "hook-server/otlp" in argv else 0
        return subprocess.CompletedProcess(list(argv), rc, stdout="", stderr="advisory error")

    bad_graph = mod.run_cargo_deny(cfg, runner=failing_graph)
    assert bad_graph.ok is False
    assert len(bad_graph.results) == 4


def test_online_cargo_deny_freshness_strict_cargo_home_and_text_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SOL-6 / QA-06: online mode fails closed without active CARGO_HOME DB and emits freshness in text & JSON."""
    mod = _load_module()
    manifest = tmp_path / "Cargo.toml"
    policy = tmp_path / "deny.toml"
    manifest.write_text("[workspace]\n", encoding="utf-8")
    policy.write_text("[licenses]\n", encoding="utf-8")

    # Seed an unrelated ~/.cargo cache AND point CARGO_HOME to an empty directory.
    fake_home = tmp_path / "home"
    unrelated_head = fake_home / ".cargo" / "advisory-dbs" / "rustsec" / ".git" / "FETCH_HEAD"
    unrelated_head.parent.mkdir(parents=True)
    unrelated_head.write_text("unrelated\n", encoding="utf-8")
    empty_cargo_home = tmp_path / "empty-cargo-home"
    empty_cargo_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("CARGO_HOME", str(empty_cargo_home))

    def ok_runner(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        if argv[-1] == "--version":
            return subprocess.CompletedProcess(
                list(argv), 0, stdout="cargo-deny 0.19.6\n", stderr=""
            )
        return subprocess.CompletedProcess(list(argv), 0, stdout="ok\n", stderr="")

    cfg = mod.CargoDenyRunConfig(manifest, policy, "online")
    missing = mod.run_cargo_deny(cfg, runner=ok_runner)
    assert missing.ok is False
    assert missing.advisory_db_freshness_utc is None
    assert "freshness unavailable" in str(missing.error)
    assert "advisory_db_freshness_utc=unavailable" in mod._format_receipt(missing, as_json=False)

    # Seed an unrelated sibling DB inside active CARGO_HOME (different remote URL) -> STILL FAILS (SOL-6 / D2-03).
    unrelated_sibling = empty_cargo_home / "advisory-dbs" / "other-db" / ".git"
    unrelated_sibling.mkdir(parents=True)
    (unrelated_sibling / "config").write_text(
        '[remote "origin"]\n\turl = https://example.invalid/unrelated-db\n', encoding="utf-8"
    )
    (unrelated_sibling / "FETCH_HEAD").write_text("unrelated-fresh\n", encoding="utf-8")
    still_missing = mod.run_cargo_deny(cfg, runner=ok_runner)
    assert still_missing.ok is False
    assert still_missing.advisory_db_freshness_utc is None

    # Populate the configured default RustSec DB (fresh clone without FETCH_HEAD, using HEAD ref) -> succeeds!
    active_git = empty_cargo_home / "advisory-dbs" / "rustsec-advisory-db" / ".git"
    (active_git / "refs" / "heads").mkdir(parents=True)
    (active_git / "config").write_text(
        '[remote "origin"]\n\turl = https://github.com/RustSec/advisory-db.git\n', encoding="utf-8"
    )
    (active_git / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (active_git / "refs" / "heads" / "main").write_text("deadbeef\n", encoding="utf-8")
    fresh = mod.run_cargo_deny(cfg, runner=ok_runner)
    assert fresh.ok is True
    assert fresh.advisory_db_freshness_utc is not None
    text_out = mod._format_receipt(fresh, as_json=False)
    assert f"advisory_db_freshness_utc={fresh.advisory_db_freshness_utc}" in text_out
    parsed_json = json.loads(mod._format_receipt(fresh, as_json=True))
    assert parsed_json["ok"] is True
    assert parsed_json["advisory_db_freshness_utc"] == fresh.advisory_db_freshness_utc

    # Custom db-path (incl. $ENV expansion) and case-sensitive custom db-urls (SOL-6 / D3-08).
    custom_db_root = tmp_path / "custom-dbs"
    monkeypatch.setenv("CUSTOM_DENY_DBS", str(custom_db_root))
    custom_policy = tmp_path / "custom-deny.toml"
    custom_policy.write_text(
        '[advisories]\ndb-path = "$CUSTOM_DENY_DBS"\n'
        'db-urls = ["https://example.invalid/Team/DB"]\n',
        encoding="utf-8",
    )
    custom_cfg = mod.CargoDenyRunConfig(manifest, custom_policy, "online")
    assert mod.run_cargo_deny(custom_cfg, runner=ok_runner).ok is False
    # Wrong-case sibling `/team/db`, uppercase `.GIT`, query `?db=other`, and malformed bracketed host MUST NOT match or crash (D3-08 / D4-04 / D4-06).
    for dir_name, url in (
        ("wrong-case", "https://example.invalid/team/db"),
        ("upper-git", "https://example.invalid/Team/DB.GIT"),
        ("with-query", "https://example.invalid/Team/DB?db=other"),
        ("malformed-url", "https://[bad-host/Team/DB"),
    ):
        bad_git = custom_db_root / dir_name / ".git"
        bad_git.mkdir(parents=True)
        (bad_git / "config").write_text(f'[remote "origin"]\n\turl = {url}\n', encoding="utf-8")
        (bad_git / "FETCH_HEAD").write_text("bad\n", encoding="utf-8")
    bad_res = mod.run_cargo_deny(custom_cfg, runner=ok_runner)
    assert bad_res.ok is False
    bad_json = json.loads(mod._format_receipt(bad_res, as_json=True))
    assert bad_json["ok"] is False
    # Exact-case origin succeeds!
    custom_git = custom_db_root / "org-db" / ".git"
    custom_git.mkdir(parents=True)
    (custom_git / "config").write_text(
        '[remote "origin"]\n\turl = https://EXAMPLE.INVALID/Team/DB.git\n', encoding="utf-8"
    )
    (custom_git / "FETCH_HEAD").write_text("ok\n", encoding="utf-8")
    custom_ok = mod.run_cargo_deny(custom_cfg, runner=ok_runner)
    assert custom_ok.ok is True
    assert custom_ok.advisory_db_freshness_utc is not None
    # Unset CARGO_HOME still expands explicit `$CARGO_HOME/advisory-dbs` to `$HOME/.cargo/advisory-dbs` (SOL-6).
    monkeypatch.delenv("CARGO_HOME", raising=False)
    unset_policy = tmp_path / "unset-cargo-home.toml"
    unset_policy.write_text(
        '[advisories]\ndb-path = "$CARGO_HOME/advisory-dbs"\n', encoding="utf-8"
    )
    home_rustsec = fake_home / ".cargo" / "advisory-dbs" / "rustsec-default" / ".git"
    home_rustsec.mkdir(parents=True)
    (home_rustsec / "config").write_text(
        '[remote "origin"]\n\turl = https://github.com/RustSec/advisory-db\n', encoding="utf-8"
    )
    (home_rustsec / "FETCH_HEAD").write_text("home-fresh\n", encoding="utf-8")
    assert (
        mod.run_cargo_deny(
            mod.CargoDenyRunConfig(manifest, unset_policy, "online"), runner=ok_runner
        ).ok
        is True
    )
    # Restore CARGO_HOME and verify duplicate clone for the SAME origin fails closed (SOL-6).
    monkeypatch.setenv("CARGO_HOME", str(empty_cargo_home))
    dup_git = custom_db_root / "org-db-dup" / ".git"
    dup_git.mkdir(parents=True)
    (dup_git / "config").write_text(
        '[remote "origin"]\n\turl = https://example.invalid/Team/DB\n', encoding="utf-8"
    )
    (dup_git / "FETCH_HEAD").write_text("dup-fresher\n", encoding="utf-8")
    assert mod.run_cargo_deny(custom_cfg, runner=ok_runner).ok is False
