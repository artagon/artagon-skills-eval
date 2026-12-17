"""WP2 D7: `mcp compile` uniform flags, ledger-owned server pruning, and `mcp check` views."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from typing import Any, cast

from typer.testing import CliRunner

from artagon_agent_gen.cli.commands.mcp import mcp_app
from artagon_agent_gen.domain.config.drift import DriftEntry, DriftKind, DriftReport
from artagon_agent_gen.domain.errors import ExitCode, ReasonCode
from artagon_agent_gen.domain.primitives import RawSafeRelPath
from artagon_agent_gen.shell.mcp._change_report import (
    build_change_stats,
    change_payload,
    change_text,
    render_diff_text,
    strip_diffs,
)
from artagon_agent_gen.shell.mcp._state_ledger import LEDGER_REL_PATH

_SECRET_CANARY = "ghp_WP2_DIFF_CANARY_SECRET_987654"
_SERVERS: dict[str, dict[str, object]] = {
    "context7": {"transport": "http", "url": "http://127.0.0.1:8090/servers/context7/mcp"},
    "tavily": {"transport": "http", "url": "http://127.0.0.1:8090/servers/tavily/mcp"},
}


def _write_spec(path: Path, *names: str, secret: bool = False) -> Path:
    servers: dict[str, object] = {name: _SERVERS[name] for name in names}
    doc: dict[str, object] = {
        "scope": {"kind": "user"},
        "providers": ["claude", "codex"],
        "servers": servers,
    }
    if secret:
        doc["allow_literal_secrets"] = True
        servers["github"] = {
            "transport": "stdio",
            "command": "github-mcp-server",
            "env": {"GITHUB_TOKEN": {"kind": "literal_secret", "value": _SECRET_CANARY}},
        }
    path.write_text(json.dumps(doc) + "\n", encoding="utf-8")
    return path


def _invoke(*args: str) -> tuple[int, str]:
    result = CliRunner().invoke(mcp_app, list(args))
    return result.exit_code, result.stdout


def _invoke_json(*args: str) -> tuple[int, dict[str, Any]]:
    code, out = _invoke(*args, "--format", "json")
    return code, cast("dict[str, Any]", json.loads(out))


def _tree(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _files_naming(root: Path, needle: str) -> list[str]:
    ledger = str(LEDGER_REL_PATH)
    return sorted(
        rel for rel, data in _tree(root).items() if rel != ledger and needle.encode() in data
    )


def test_mcp_compile_dry_run_on_missing_root_writes_nothing(tmp_path: Path) -> None:
    spec = _write_spec(tmp_path / "spec.json", "context7", "tavily")
    root = tmp_path / "missing-root"

    code, payload = _invoke_json(
        "compile", "--spec", str(spec), "-o", str(root), "--dry-run", "--diff", "--stat"
    )
    assert code == int(ExitCode.OK)
    assert payload["command"] == "mcp compile"
    assert payload["dry_run"] is True
    assert not root.exists()
    assert {entry["kind"] for entry in payload["diffs"]} == {DriftKind.MISSING.value}
    assert payload["stat"]["files_changed"] == len(payload["diffs"]) >= 2
    assert payload["stat"]["insertions"] > 0
    assert "prune" not in payload

    code, text = _invoke(
        "compile", "--spec", str(spec), "-o", str(root), "--dry-run", "--diff", "--stat"
    )
    assert code == int(ExitCode.OK)
    assert "file(s) changed" in text
    assert "(missing)" in text
    assert not root.exists()

    code, payload = _invoke_json("sync", "--spec", str(spec), "-o", str(root), "--dry-run")
    assert code == int(ExitCode.OK)
    assert payload["command"] == "mcp sync"
    assert "diffs" not in payload
    assert "stat" not in payload


def test_mcp_prune_removes_only_ledger_owned_excluded_servers(tmp_path: Path) -> None:
    both = _write_spec(tmp_path / "both.json", "context7", "tavily")
    only = _write_spec(tmp_path / "only.json", "context7")
    root = tmp_path / "root"
    root.mkdir()

    code, payload = _invoke_json("compile", "--spec", str(both), "-o", str(root), "--prune")
    assert code == int(ExitCode.OK), payload
    assert payload["prune"] == {"pruned": [], "skipped": [], "dry_run": False}
    ledger_path = root / str(LEDGER_REL_PATH)
    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    assert ledger["mcp"] == {"claude": ["context7", "tavily"], "codex": ["context7", "tavily"]}
    assert (ledger_path.stat().st_mode & 0o777) == 0o600
    server_files = _files_naming(root, "tavily")
    assert len(server_files) == 2

    json_file = next(root / rel for rel in server_files if not rel.endswith(".toml"))
    toml_file = next(root / rel for rel in server_files if rel.endswith(".toml"))
    doc = json.loads(json_file.read_text(encoding="utf-8"))
    doc["mcpServers"]["hand-added"] = {"type": "http", "url": "http://127.0.0.1:9/mcp"}
    json_file.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    assert invoke_ok("compile", "--spec", str(both), "-o", str(root))

    code, payload = _invoke_json(
        "check", "--spec", str(only), "-o", str(root), "--stat", "--no-diff"
    )
    assert code == int(ExitCode.DRIFT)
    assert payload["reason_code"] == ReasonCode.DRIFT_DETECTED.value
    entries = payload["drift"]["entries"]
    orphans = [entry for entry in entries if entry["kind"] == DriftKind.ORPHAN.value]
    others = [entry for entry in entries if entry["kind"] != DriftKind.ORPHAN.value]
    assert sorted(entry["rel_path"] for entry in orphans) == server_files
    assert all(entry["kind"] == DriftKind.MODIFIED.value for entry in others)
    assert all(entry["diff"] is None for entry in entries)
    assert payload["stat"]["files_changed"] == len(entries)

    code, text = _invoke("check", "--spec", str(only), "-o", str(root), "--stat")
    assert code == int(ExitCode.DRIFT)
    assert f"{len(entries)} file(s) changed" in text

    before = _tree(root)
    code, payload = _invoke_json(
        "compile", "--spec", str(only), "-o", str(root), "--prune", "--dry-run", "--diff"
    )
    assert code == int(ExitCode.OK)
    assert payload["prune"] == {"pruned": server_files, "skipped": [], "dry_run": True}
    assert {entry["kind"] for entry in payload["diffs"]} == {DriftKind.MODIFIED.value}
    assert set(server_files) <= {entry["rel_path"] for entry in payload["diffs"]}
    for rel in server_files:
        assert "context7" in payload["previews"][rel]
        assert "tavily" not in payload["previews"][rel]
    changed = len(payload["diffs"])
    assert _tree(root) == before

    code, text = _invoke("compile", "--spec", str(only), "-o", str(root), "--prune", "--stat")
    assert code == int(ExitCode.OK), text
    assert "pruned=2 skipped=0" in text
    assert f"{changed} file(s) changed" in text
    pruned_doc = json.loads(json_file.read_text(encoding="utf-8"))
    assert sorted(pruned_doc["mcpServers"]) == ["context7", "hand-added"]
    assert sorted(tomllib.loads(toml_file.read_text(encoding="utf-8"))["mcp_servers"]) == [
        "context7"
    ]
    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    assert ledger["mcp"] == {"claude": ["context7"], "codex": ["context7"]}

    code, payload = _invoke_json("check", "--spec", str(only), "-o", str(root), "--stat")
    assert code == int(ExitCode.OK), payload
    assert payload["clean"] is True
    assert payload["stat"]["files_changed"] == 0


def invoke_ok(*args: str) -> bool:
    """Return True when the command exits 0 (helper keeps flow assertions compact)."""
    return _invoke(*args)[0] == int(ExitCode.OK)


def test_mcp_sync_without_prune_never_creates_ledger_or_removes_servers(tmp_path: Path) -> None:
    both = _write_spec(tmp_path / "both.json", "context7", "tavily")
    only = _write_spec(tmp_path / "only.json", "context7")
    root = tmp_path / "root"
    root.mkdir()
    assert invoke_ok("sync", "--spec", str(both), "-o", str(root))
    assert invoke_ok("compile", "--spec", str(only), "-o", str(root))
    assert not (root / ".agent-gen").exists()
    assert len(_files_naming(root, "tavily")) == 2

    code, payload = _invoke_json("compile", "--spec", str(only), "-o", str(root), "--prune")
    assert code == int(ExitCode.OK)
    assert payload["prune"]["pruned"] == []
    assert len(_files_naming(root, "tavily")) == 2

    code, payload = _invoke_json("check", "--spec", str(only), "-o", str(root))
    assert code == int(ExitCode.OK)
    assert "stat" not in payload


def test_mcp_diff_output_redacts_literal_secrets(tmp_path: Path) -> None:
    spec = _write_spec(tmp_path / "secret.json", "context7", secret=True)
    root = tmp_path / "root"
    root.mkdir()
    assert invoke_ok("compile", "--spec", str(spec), "-o", str(root))
    secret_files = _files_naming(root, _SECRET_CANARY)
    assert secret_files
    for rel in secret_files:
        path = root / rel
        path.write_text(path.read_text(encoding="utf-8") + "\n", encoding="utf-8")

    for fmt in ("json", "text"):
        code, out = _invoke(
            "compile",
            "--spec",
            str(spec),
            "-o",
            str(root),
            "--dry-run",
            "--diff",
            "--stat",
            "--format",
            fmt,
        )
        assert code == int(ExitCode.OK), out
        assert _SECRET_CANARY not in out

    code, out = _invoke("check", "--spec", str(spec), "-o", str(root), "--format", "json")
    assert code == int(ExitCode.DRIFT)
    assert _SECRET_CANARY not in out

    malformed = root / str(LEDGER_REL_PATH)
    malformed.parent.mkdir()
    malformed.write_text("[]\n", encoding="utf-8")
    code, payload = _invoke_json("compile", "--spec", str(spec), "-o", str(root), "--prune")
    assert code == int(ExitCode.IO_CONFIG)
    assert payload["reason_code"] == ReasonCode.IO_CONFIG_ERROR.value


def test_change_report_helpers_are_deterministic_and_optional() -> None:
    modified = DriftEntry(
        rel_path=RawSafeRelPath("a.json"),
        kind=DriftKind.MODIFIED,
        diff="--- a.json\n+++ a.json\n@@ -1 +1,2 @@\n-old\n+new\n+more",
    )
    missing = DriftEntry(rel_path=RawSafeRelPath("b.toml"), kind=DriftKind.MISSING)
    orphan = DriftEntry(rel_path=RawSafeRelPath("c.md"), kind=DriftKind.ORPHAN)
    drift = DriftReport(entries=(modified, missing, orphan))
    expected = {"b.toml": "x = 1\ny = 2\n"}

    stats = build_change_stats(drift, expected)
    assert [(row.kind, row.insertions, row.deletions) for row in stats] == [
        ("modified", 2, 1),
        ("missing", 2, 0),
        ("orphan", 0, 0),
    ]
    assert change_payload(None, expected, diff=True, stat=True) == {}
    assert change_text(None, expected, diff=True, stat=True) == ""
    assert change_payload(drift, expected, diff=False, stat=False) == {}
    payload = change_payload(drift, expected, diff=True, stat=True)
    assert payload["stat"] == {
        "files": [row.to_dict() for row in stats],
        "files_changed": 3,
        "insertions": 4,
        "deletions": 1,
    }
    rendered = render_diff_text(drift)
    assert rendered.endswith("# b.toml (missing)\n# c.md (orphan)\n")
    assert "+more\n# b.toml" in rendered
    text = change_text(drift, expected, diff=True, stat=True)
    assert text.endswith(" 3 file(s) changed, 4 insertion(s)(+), 1 deletion(s)(-)\n")
    assert all(entry.diff is None for entry in strip_diffs(drift).entries)
    assert [entry.kind for entry in strip_diffs(drift).entries] == [e.kind for e in drift.entries]
