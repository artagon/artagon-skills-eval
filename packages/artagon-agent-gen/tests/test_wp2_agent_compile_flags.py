"""WP2 D7: uniform `compile` flags and the confined ORPHAN ledger for agent artifacts."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, cast

import pytest

from artagon_agent_gen.cli import main as cli_main
from artagon_agent_gen.domain.config.drift import DriftKind
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.primitives import RawSafeRelPath
from artagon_agent_gen.shell.bootstrap import build_app_context, open_confined_root
from artagon_agent_gen.shell.mcp._state_ledger import (
    LEDGER_REL_PATH,
    StateLedger,
    find_agent_orphans,
    load_state_ledger,
    remove_confined_file,
)

_AGENT_TEMPLATE = """  - slug: {slug}
    description: Read-only {slug}.
    policy:
      kind: read_only
    capabilities:
      - kind: file_read
    targets: [claude, antigravity]
    body:
      kind: markdown
      markdown: |
        # {slug}

        Inspect files without editing.
"""


def _write_spec(path: Path, *slugs: str) -> Path:
    agents = "".join(_AGENT_TEMPLATE.format(slug=slug) for slug in slugs)
    path.write_text(
        f"schema_version: agent-gen/v2\nname: wp2-demo\nagents:\n{agents}", encoding="utf-8"
    )
    return path


def _tree(root: Path) -> dict[str, bytes]:
    if not root.exists():
        return {}
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.is_symlink()
    }


def _json_run(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, dict[str, Any]]:
    code = cli_main([*args, "--format", "json"])
    return code, cast("dict[str, Any]", json.loads(capsys.readouterr().out))


def _text_run(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str]:
    code = cli_main(list(args))
    return code, capsys.readouterr().out


def _kinds(payload: dict[str, Any], key: str) -> set[str]:
    return {entry["kind"] for entry in payload[key]}


def test_compile_dry_run_is_exit_zero_with_zero_writes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    spec = _write_spec(tmp_path / "bundle.yaml", "scout")
    out_dir = tmp_path / "out"

    code, payload = _json_run(
        capsys, "compile", str(spec), "-o", str(out_dir), "--dry-run", "--diff", "--stat"
    )
    assert code == int(ExitCode.OK)
    assert payload["dry_run"] is True
    assert not out_dir.exists()
    expected_paths = sorted(art["rel_path"] for art in payload["artifacts"])
    assert sorted(payload["write_report"]["written"]) == expected_paths
    assert payload["write_report"]["unchanged"] == []
    assert _kinds(payload, "diffs") == {DriftKind.MISSING.value}
    assert payload["stat"]["files_changed"] == len(expected_paths)
    assert payload["stat"]["insertions"] > 0
    assert payload["stat"]["deletions"] == 0

    code, payload = _json_run(capsys, "compile", str(spec), "-o", str(out_dir))
    assert code == int(ExitCode.OK)
    assert "dry_run" not in payload
    assert "diffs" not in payload
    assert "stat" not in payload
    assert "prune" not in payload
    assert not (out_dir / ".agent-gen").exists()
    before = _tree(out_dir)
    assert sorted(before) == expected_paths

    code, payload = _json_run(capsys, "compile", str(spec), "-o", str(out_dir), "--dry-run")
    assert code == int(ExitCode.OK)
    assert payload["write_report"]["written"] == []
    assert sorted(payload["write_report"]["unchanged"]) == expected_paths
    assert _tree(out_dir) == before


def test_compile_dry_run_diff_and_stat_text_leave_modified_file_untouched(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    spec = _write_spec(tmp_path / "bundle.yaml", "scout")
    out_dir = tmp_path / "out"
    assert cli_main(["compile", str(spec), "-o", str(out_dir)]) == int(ExitCode.OK)
    _ = capsys.readouterr()
    victim = next(path for path in sorted(out_dir.rglob("*.md")) if path.is_file())
    victim.write_text(victim.read_text(encoding="utf-8") + "LOCAL EDIT\n", encoding="utf-8")
    edited = _tree(out_dir)

    code, text = _text_run(
        capsys, "compile", str(spec), "-o", str(out_dir), "--dry-run", "--diff", "--stat"
    )
    assert code == int(ExitCode.OK)
    assert "dry-run: no files written" in text
    assert "LOCAL EDIT" not in text
    assert "(modified)" in text
    assert "1 file(s) changed" in text
    assert _tree(out_dir) == edited

    code, payload = _json_run(capsys, "compile", str(spec), "-o", str(out_dir), "--stat")
    assert code == int(ExitCode.OK)
    assert payload["stat"]["files"][0]["kind"] == DriftKind.MODIFIED.value
    assert "diffs" not in payload
    assert "LOCAL EDIT" not in victim.read_text(encoding="utf-8")


def test_check_reports_orphans_and_prune_removes_only_unmodified_owned_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    spec = _write_spec(tmp_path / "bundle.yaml", "scout", "helper")
    out_dir = tmp_path / "out"

    code, payload = _json_run(capsys, "compile", str(spec), "-o", str(out_dir), "--prune")
    assert code == int(ExitCode.OK)
    assert payload["prune"] == {"pruned": [], "skipped": [], "dry_run": False}
    ledger_path = out_dir / str(LEDGER_REL_PATH)
    assert ledger_path.is_file()
    assert (ledger_path.stat().st_mode & 0o777) == 0o600
    helper_paths = sorted(
        art["rel_path"] for art in payload["artifacts"] if "helper" in art["rel_path"]
    )
    assert len(helper_paths) >= 2

    _ = _write_spec(spec, "scout")
    code, payload = _json_run(capsys, "check", str(spec), "-o", str(out_dir), "--stat", "--no-diff")
    assert code == int(ExitCode.DRIFT)
    assert payload["reason_code"] == ReasonCode.DRIFT_DETECTED.value
    orphans = [entry for entry in payload["drifts"] if entry["kind"] == DriftKind.ORPHAN.value]
    assert sorted(entry["rel_path"] for entry in orphans) == helper_paths
    assert all(entry["diff"] is None for entry in payload["drifts"])
    assert payload["stat"]["files_changed"] == len(helper_paths)

    code, text = _text_run(capsys, "check", str(spec), "-o", str(out_dir), "--stat")
    assert code == int(ExitCode.DRIFT)
    assert f"{len(helper_paths)} file(s) changed" in text

    before = _tree(out_dir)
    code, payload = _json_run(
        capsys, "compile", str(spec), "-o", str(out_dir), "--prune", "--dry-run", "--diff"
    )
    assert code == int(ExitCode.OK)
    assert payload["prune"] == {"pruned": helper_paths, "skipped": [], "dry_run": True}
    assert _kinds(payload, "diffs") == {DriftKind.ORPHAN.value}
    assert _tree(out_dir) == before

    modified = out_dir / helper_paths[0]
    modified.write_text("user-owned content\n", encoding="utf-8")
    code, text = _text_run(capsys, "compile", str(spec), "-o", str(out_dir), "--prune")
    assert code == int(ExitCode.OK)
    assert f"pruned={len(helper_paths) - 1} skipped=1" in text
    assert modified.read_text(encoding="utf-8") == "user-owned content\n"
    assert all(not (out_dir / rel).exists() for rel in helper_paths[1:])

    code, payload = _json_run(capsys, "check", str(spec), "-o", str(out_dir), "--stat")
    assert code == int(ExitCode.OK)
    assert payload["drifts"] == []
    assert payload["stat"]["files_changed"] == 0


def test_prune_respects_target_scope_and_refuses_symlinked_orphans(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    spec = _write_spec(tmp_path / "bundle.yaml", "scout", "helper")
    out_dir = tmp_path / "out"
    code, payload = _json_run(capsys, "compile", str(spec), "-o", str(out_dir), "--prune")
    assert code == int(ExitCode.OK)
    helper_paths = sorted(
        art["rel_path"] for art in payload["artifacts"] if "helper" in art["rel_path"]
    )
    claude_helpers = [rel for rel in helper_paths if rel.startswith("claude/")]
    other_helpers = [rel for rel in helper_paths if not rel.startswith("claude/")]
    assert claude_helpers
    assert other_helpers

    _ = _write_spec(spec, "scout")
    code, payload = _json_run(
        capsys, "compile", str(spec), "-o", str(out_dir), "-t", "claude", "--prune"
    )
    assert code == int(ExitCode.OK)
    assert payload["prune"]["pruned"] == claude_helpers
    assert all((out_dir / rel).is_file() for rel in other_helpers)

    outside = tmp_path / "outside.md"
    outside.write_text("outside the confined root\n", encoding="utf-8")
    link = out_dir / other_helpers[0]
    link.unlink()
    link.symlink_to(outside)
    code, payload = _json_run(capsys, "compile", str(spec), "-o", str(out_dir), "--prune")
    assert code == int(ExitCode.OK)
    assert other_helpers[0] not in payload["prune"]["pruned"]
    assert link.is_symlink()
    assert outside.read_text(encoding="utf-8") == "outside the confined root\n"
    assert all(not (out_dir / rel).exists() for rel in other_helpers[1:])


def test_malformed_ledger_fails_closed_for_prune_and_check(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    spec = _write_spec(tmp_path / "bundle.yaml", "scout")
    out_dir = tmp_path / "out"
    assert cli_main(["compile", str(spec), "-o", str(out_dir), "--prune"]) == int(ExitCode.OK)
    _ = capsys.readouterr()
    ledger_path = out_dir / str(LEDGER_REL_PATH)
    victim = tmp_path / "victim.md"
    victim.write_text("outside the output root\n", encoding="utf-8")
    entry = {"target": "claude", "sha256": hashlib.sha256(victim.read_bytes()).hexdigest()}
    before = {rel: data for rel, data in _tree(out_dir).items() if rel != str(LEDGER_REL_PATH)}

    hostile_keys = ("../victim.md", str(victim), "claude/../../victim.md", "")
    for key in hostile_keys:
        ledger_path.write_text(
            json.dumps({"schema_version": 1, "agents": {key: entry}}) + "\n", encoding="utf-8"
        )
        for command in ("compile", "check"):
            extra = ("--prune",) if command == "compile" else ()
            code, payload = _json_run(capsys, command, str(spec), "-o", str(out_dir), *extra)
            assert code == int(ExitCode.IO_CONFIG), key
            assert payload["reason_code"] == ReasonCode.IO_CONFIG_ERROR.value
    assert victim.read_text(encoding="utf-8") == "outside the output root\n"
    ledger_path.unlink()
    assert _tree(out_dir) == before

    for doc in ({"schema_version": 2}, {"agents": {"a.md": {"target": "claude"}}}, {"extra": 1}):
        ledger_path.write_text(json.dumps(doc) + "\n", encoding="utf-8")
        code, payload = _json_run(capsys, "compile", str(spec), "-o", str(out_dir), "--prune")
        assert code == int(ExitCode.IO_CONFIG), doc

    ledger_path.write_text("not json", encoding="utf-8")
    code, payload = _json_run(capsys, "compile", str(spec), "-o", str(out_dir), "--prune")
    assert code == int(ExitCode.IO_CONFIG)


def test_ledger_primitives_refuse_inode_swaps_and_read_only_roots(tmp_path: Path) -> None:
    ctx = build_app_context()
    root_dir = tmp_path / "root"
    (root_dir / "sub").mkdir(parents=True)
    target = root_dir / "sub" / "file.md"
    target.write_text("owned\n", encoding="utf-8")
    rel = RawSafeRelPath("sub/file.md")

    with open_confined_root(ctx, root_dir, writable=False) as read_only:
        assert load_state_ledger(read_only, ctx.fs) == StateLedger()
        with pytest.raises(DomainError) as exc_info:
            _ = remove_confined_file(read_only, rel, None)
        assert exc_info.value.exit_code is ExitCode.IO_CONFIG

    with open_confined_root(ctx, root_dir, writable=True) as root:
        assert remove_confined_file(root, rel, target.stat().st_ino + 1) is False
        assert target.is_file()
        assert remove_confined_file(root, RawSafeRelPath("missing/file.md"), None) is False
        assert remove_confined_file(root, RawSafeRelPath("sub/absent.md"), None) is False
        assert remove_confined_file(root, RawSafeRelPath("sub"), None) is False
        assert remove_confined_file(root, rel, target.stat().st_ino) is True
    assert not target.exists()

    ledger = StateLedger.model_validate(
        {
            "agents": {
                "claude/agents/a.md": {"target": "claude", "sha256": "a" * 64},
                "antigravity/agents/b.md": {"target": "antigravity", "sha256": "b" * 64},
            }
        }
    )
    assert [str(p) for p in find_agent_orphans(ledger, (), None)] == [
        "antigravity/agents/b.md",
        "claude/agents/a.md",
    ]
    scoped = find_agent_orphans(ledger, (), frozenset({HarnessId.CLAUDE}))
    assert [str(p) for p in scoped] == ["claude/agents/a.md"]
