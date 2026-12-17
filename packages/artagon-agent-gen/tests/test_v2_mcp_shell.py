"""Stateful, security, schema, golden-parity, and CLI tests for Phase 2B MCP shell & CLI."""

from __future__ import annotations

import ast
import json
import os
import stat
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import cast

import jsonschema
import pytest
from hypothesis import settings as hypothesis_settings, strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, precondition, rule
from pydantic import SecretStr
from typer.testing import CliRunner

from artagon_agent_gen.cli.commands.mcp import mcp_app
from artagon_agent_gen.cli.output import (
    OutputFormat,
    emit_domain_error,
    emit_json,
    escape_markup,
    get_stderr_logger,
)
from artagon_agent_gen.domain.collections import pmap_from
from artagon_agent_gen.domain.config import (
    AdditiveJsonObject,
    ConfigPlan,
    DriftKind,
    OwnedReplace,
    OwnedTomlTables,
    PinnedRootId,
    PlannedFile,
    ProjectScope,
    RefuseOverwrite,
    UserScope,
    WriteDestination,
)
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses import ACTIVE_MCP_TARGETS, HARNESS_REGISTRY, HarnessId
from artagon_agent_gen.domain.mcp import (
    McpAccessMode,
    McpBundleSpec,
    McpPermissionsSpec,
    McpPolicyPreset,
    McpPolicySpec,
    McpProviderPolicyOverride,
    McpServerPolicy,
    McpTimeouts,
    McpToolFilter,
    SseMcpServer,
    StdioMcpServer,
    StreamableHttpMcpServer,
)
from artagon_agent_gen.domain.primitives import (
    FileMode,
    RawEnvVarName,
    RawMcpArgStr,
    RawMcpCommandStr,
    RawMcpHeaderName,
    RawMcpServerKey,
    RawMcpToolPattern,
    RawSafeRelPath,
    SafeRelPath,
)
from artagon_agent_gen.domain.security import EnvRefValue, LiteralSecretValue
from artagon_agent_gen.ports.emitter import ConfigMergeEmitter, PermissionView
from artagon_agent_gen.ports.filesystem import ExistingFileSnapshot
from artagon_agent_gen.shell.bootstrap import build_app_context
from artagon_agent_gen.shell.config import (
    apply_additive_json_merge,
    apply_owned_toml_tables,
    check_config_drift,
    execute_config_plan,
)
from artagon_agent_gen.shell.fs import DirFdFilesystemAdapter
from artagon_agent_gen.shell.loaders import (
    load_mcp_bundle,
    load_mcp_policy,
    load_mcp_servers_map,
    load_tool_groups_catalog,
)
from artagon_agent_gen.shell.mcp import (
    McpEmitSpec,
    check_mcp,
    export_mcp_schema,
    export_mcp_schema_dict,
    get_mcp_emitter,
    init_mcp_policy,
    print_mcp_permissions,
    render_agy_permission_snippet_data,
    sync_mcp,
)

from ._support.fakes.env_git import FrozenEnvFake, StaticGitFake
from ._support.fakes.filesystem import InMemoryFilesystemFake
from ._support.schema_helper import validate_instance as _validate_instance

TESTS_DIR = Path(__file__).resolve().parent
PACKAGE_ROOT = TESTS_DIR.parent
GOLDEN_ROOT = TESTS_DIR / "fixtures" / "golden_v1"
BUNDLED_SHELL_CATALOG = (
    PACKAGE_ROOT / "src" / "artagon_agent_gen" / "shell" / "mcp" / "data" / "mcp-tool-groups.json"
)
CANONICAL_REPO_CATALOG = TESTS_DIR / "fixtures" / "upstream" / "mcp-tool-groups.json"

_MANAGED_DIR = RawSafeRelPath("managed")
_JSON_REL = RawSafeRelPath("managed/mcp.json")
_TOML_REL = RawSafeRelPath("managed/config.toml")
_PLAIN_REL = RawSafeRelPath("managed/notes.txt")
_ORPHAN_REL = RawSafeRelPath("managed/stale-orphan.json")


def _make_stateful_plan(root_id: PinnedRootId, revision: int) -> ConfigPlan:
    json_content = (
        json.dumps(
            {
                "mcpServers": {
                    "context7": {
                        "type": "http",
                        "url": f"http://127.0.0.1:8090/v{revision}/mcp",
                    }
                }
            },
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )
    toml_content = f'[mcp_servers.context7]\nurl = "http://127.0.0.1:8090/v{revision}/mcp"\n'
    plain_content = f"revision={revision}\n"
    scope = ProjectScope(kind="project")
    files = (
        PlannedFile(
            destination=WriteDestination(
                harness=HarnessId.CLAUDE,
                surface="mcp",
                scope=scope,
                rel_path=_JSON_REL,
                root_id=root_id,
            ),
            operations=(
                AdditiveJsonObject(
                    kind="additive_json_object",
                    managed_key_path=("mcpServers",),
                    max_mode=0o600,
                ),
            ),
            content=json_content,
            preview_content=json_content,
            is_secret_bearing=True,
        ),
        PlannedFile(
            destination=WriteDestination(
                harness=HarnessId.CODEX,
                surface="mcp",
                scope=scope,
                rel_path=_TOML_REL,
                root_id=root_id,
            ),
            operations=(
                OwnedTomlTables(
                    kind="owned_toml_tables",
                    managed_tables=(RawMcpServerKey("context7"),),
                    max_mode=0o600,
                ),
            ),
            content=toml_content,
            preview_content=toml_content,
            is_secret_bearing=True,
        ),
        PlannedFile(
            destination=WriteDestination(
                harness=HarnessId.CLAUDE,
                surface="settings",
                scope=scope,
                rel_path=_PLAIN_REL,
                root_id=root_id,
            ),
            operations=(OwnedReplace(kind="owned_replace", mode=0o644),),
            content=plain_content,
            preview_content=plain_content,
            is_secret_bearing=False,
        ),
    )
    return ConfigPlan.from_files(files)


def _snapshot_fake_tree(
    fs: InMemoryFilesystemFake,
    root_path: Path,
) -> dict[str, tuple[str, bytes, int, int]]:
    norm = str(root_path.resolve(strict=False))
    bucket = fs._nodes.get(norm, {})
    return {
        path: (node.kind, node.content, node.mode, node.nlink)
        for path, node in sorted(bucket.items())
    }


# ---------------------------------------------------------------------------
# 1. ConfigSyncStateMachine ([ASTRA-7]) + Deterministic Real-Disk Replay
# ---------------------------------------------------------------------------


class ConfigSyncStateMachine(RuleBasedStateMachine):
    """Stateful model verifying all 6 DriftKinds, read-only checks, and file-#2 fault recovery."""

    def __init__(self) -> None:
        super().__init__()
        self.root_path = Path("/virtual/config-state-root")
        self.fs = InMemoryFilesystemFake()
        self.root = self.fs.open_root(self.root_path, writable=True)
        self.root_id = PinnedRootId.from_identity(self.root.root_id)
        self.revision = 1
        self.plan = _make_stateful_plan(self.root_id, self.revision)
        # Independent shadow model: rel_path -> (kind, content_bytes, mode, is_malformed)
        self.shadow: dict[str, tuple[str, bytes, FileMode, bool]] = {}

    def _expected_mode_for(self, rel_path: SafeRelPath) -> FileMode:
        return 0o600 if rel_path in (_JSON_REL, _TOML_REL) else 0o644

    def _expected_content_for(self, rel_path: SafeRelPath) -> bytes:
        for planned in self.plan.files:
            if planned.destination.rel_path == rel_path:
                return planned.content.encode("utf-8")
        raise AssertionError(f"Unknown planned path {rel_path}")

    def _classify_shadow_planned(self, planned: PlannedFile) -> DriftKind | None:
        rel = str(planned.destination.rel_path)
        entry = self.shadow.get(rel)
        if entry is None:
            return DriftKind.MISSING
        kind, content, mode, is_malformed = entry
        if kind == "symlink":
            return DriftKind.SYMLINK_REJECTED
        if is_malformed:
            return DriftKind.MALFORMED_EXISTING
        if content != planned.content.encode("utf-8"):
            return DriftKind.MODIFIED
        if mode != self._expected_mode_for(planned.destination.rel_path):
            return DriftKind.MODE_CHANGED
        return None

    def _shadow_expected_drifts(self) -> dict[str, DriftKind]:
        expected: dict[str, DriftKind] = {}
        planned_set = {str(p.destination.rel_path) for p in self.plan.files}
        for planned in self.plan.files:
            drift_kind = self._classify_shadow_planned(planned)
            if drift_kind is not None:
                expected[str(planned.destination.rel_path)] = drift_kind
        for rel, entry in self.shadow.items():
            if rel not in planned_set and entry[0] == "file":
                expected[rel] = DriftKind.ORPHAN
        return expected

    @rule(rev_delta=st.integers(min_value=1, max_value=3))
    def bump_plan_revision(self, rev_delta: int) -> None:
        self.revision += rev_delta
        self.plan = _make_stateful_plan(self.root_id, self.revision)

    @rule()
    def sync_all_clean(self) -> None:
        has_symlink = any(v[0] == "symlink" for v in self.shadow.values())
        report = execute_config_plan(self.plan, self.root, self.fs, dry_run=False, force=True)
        if has_symlink:
            assert report.error is not None
            assert report.error.reason_code is ReasonCode.SYMLINK_REJECTED
            # Update shadow only for files written before failure
            for rel_path in report.written:
                self.shadow[str(rel_path)] = (
                    "file",
                    self._expected_content_for(rel_path),
                    self._expected_mode_for(rel_path),
                    False,
                )
            return
        assert report.error is None
        assert report.failed_at is None
        for planned in self.plan.files:
            rel = planned.destination.rel_path
            self.shadow[str(rel)] = (
                "file",
                planned.content.encode("utf-8"),
                self._expected_mode_for(rel),
                False,
            )

    @rule(rel_path=st.sampled_from((_JSON_REL, _TOML_REL, _PLAIN_REL)))
    def mutate_valid_content(self, rel_path: SafeRelPath) -> None:
        if rel_path == _JSON_REL:
            raw = b'{"mcpServers": {"other": {"type": "http", "url": "https://example.invalid"}}}\n'
        elif rel_path == _TOML_REL:
            raw = b'[mcp_servers.other]\nurl = "https://example.invalid"\n'
        else:
            raw = b"mutated=true\n"
        mode = self._expected_mode_for(rel_path)
        self.fs.add_file(self.root_path, str(rel_path), raw, mode=mode)
        self.shadow[str(rel_path)] = ("file", raw, mode, False)

    @rule(rel_path=st.sampled_from((_JSON_REL, _TOML_REL)))
    def corrupt_secret_file(self, rel_path: SafeRelPath) -> None:
        raw = b"{{{broken-secret-token=CANARY_MALFORMED_SECRET_99\n"
        mode = self._expected_mode_for(rel_path)
        self.fs.add_file(self.root_path, str(rel_path), raw, mode=mode)
        self.shadow[str(rel_path)] = ("file", raw, mode, True)

    @rule(rel_path=st.sampled_from((_JSON_REL, _TOML_REL, _PLAIN_REL)))
    def chmod_wrong_mode(self, rel_path: SafeRelPath) -> None:
        raw = self._expected_content_for(rel_path)
        wrong_mode: FileMode = 0o644 if self._expected_mode_for(rel_path) == 0o600 else 0o600
        self.fs.add_file(self.root_path, str(rel_path), raw, mode=wrong_mode)
        self.shadow[str(rel_path)] = ("file", raw, wrong_mode, False)

    @rule(rel_path=st.sampled_from((_JSON_REL, _TOML_REL, _PLAIN_REL)))
    def replace_with_symlink(self, rel_path: SafeRelPath) -> None:
        self.fs.add_symlink(self.root_path, str(rel_path), "/etc/passwd")
        self.shadow[str(rel_path)] = ("symlink", b"", 0o777, False)

    @rule(rel_path=st.sampled_from((_JSON_REL, _TOML_REL, _PLAIN_REL)))
    def delete_file(self, rel_path: SafeRelPath) -> None:
        norm = str(self.root_path.resolve(strict=False))
        self.fs._nodes.get(norm, {}).pop(str(rel_path), None)
        self.shadow.pop(str(rel_path), None)

    @rule()
    def toggle_orphan_file(self) -> None:
        norm = str(self.root_path.resolve(strict=False))
        if str(_ORPHAN_REL) in self.shadow:
            self.fs._nodes.get(norm, {}).pop(str(_ORPHAN_REL), None)
            self.shadow.pop(str(_ORPHAN_REL), None)
        else:
            raw = b'{"orphan": true}\n'
            self.fs.add_file(self.root_path, str(_ORPHAN_REL), raw, mode=0o644)
            self.shadow[str(_ORPHAN_REL)] = ("file", raw, 0o644, False)

    @precondition(lambda self: not any(v[0] == "symlink" for v in self.shadow.values()))
    @rule()
    def inject_file2_failure_and_converge(self) -> None:
        # Force all planned files dirty so write #1 succeeds and write #2 fails deterministically.
        self.revision += 1
        self.plan = _make_stateful_plan(self.root_id, self.revision)
        first_file = self.plan.files[0].destination.rel_path
        second_file = self.plan.files[1].destination.rel_path
        before_second = self.shadow.get(str(second_file))

        self.fs._write_attempts = 0
        self.fs.inject_fail_on_write_index(2)
        partial = execute_config_plan(self.plan, self.root, self.fs, dry_run=False, force=True)
        self.fs.inject_fail_on_write_index(None)

        assert partial.written == (first_file,)
        assert partial.failed_at == second_file
        assert partial.error is not None
        assert partial.error.exit_code is ExitCode.IO_CONFIG
        self.shadow[str(first_file)] = (
            "file",
            self._expected_content_for(first_file),
            self._expected_mode_for(first_file),
            False,
        )
        # File #2 must remain completely untouched after injected failure.
        snap2 = self.fs.read_regular_snapshot(self.root, second_file)
        if before_second is None:
            assert not snap2.exists
        else:
            assert snap2.content == before_second[1]
            assert snap2.mode == before_second[2]

        # Retry converges cleanly with file #1 unchanged and remaining files written.
        retry = execute_config_plan(self.plan, self.root, self.fs, dry_run=False, force=True)
        assert retry.error is None
        assert first_file in retry.unchanged
        assert second_file in retry.written
        for planned in self.plan.files:
            rel = planned.destination.rel_path
            self.shadow[str(rel)] = (
                "file",
                planned.content.encode("utf-8"),
                self._expected_mode_for(rel),
                False,
            )

    @invariant()
    def check_drift_is_readonly_and_matches_shadow_model(self) -> None:
        before = _snapshot_fake_tree(self.fs, self.root_path)
        report = check_config_drift(self.plan, self.root, self.fs, managed_dirs=(_MANAGED_DIR,))
        after = _snapshot_fake_tree(self.fs, self.root_path)
        assert before == after, "check_config_drift mutated filesystem state!"

        actual = {str(entry.rel_path): entry.kind for entry in report.entries}
        expected = self._shadow_expected_drifts()
        assert actual == expected
        for entry in report.entries:
            if entry.kind is DriftKind.MALFORMED_EXISTING and entry.is_secret_bearing:
                assert entry.diff is None
                assert entry.actual_sha256 is not None
                assert entry.expected_sha256 is not None


ConfigSyncStateMachine.TestCase.settings = hypothesis_settings(
    max_examples=25,
    stateful_step_count=15,
    deadline=None,
)
TestConfigSyncStateMachine = ConfigSyncStateMachine.TestCase


def test_config_sync_fixed_trace_replay_on_real_disk(tmp_path: Path) -> None:
    """Deterministic trace replayed on real DirFdFilesystemAdapter covering all 6 DriftKinds."""
    fs = DirFdFilesystemAdapter()
    root = fs.open_root(tmp_path, writable=True)
    try:
        root_id = PinnedRootId.from_identity(root.root_id)
        plan = _make_stateful_plan(root_id, revision=1)

        # 1. All MISSING initially
        d0 = check_config_drift(plan, root, fs, managed_dirs=(_MANAGED_DIR,))
        assert {str(e.rel_path): e.kind for e in d0.entries} == {
            str(_JSON_REL): DriftKind.MISSING,
            str(_TOML_REL): DriftKind.MISSING,
            str(_PLAIN_REL): DriftKind.MISSING,
        }
        assert d0.exit_code is ExitCode.DRIFT

        # 2. Clean sync + 0o600 clamping on real disk
        r1 = execute_config_plan(plan, root, fs)
        assert r1.error is None
        assert len(r1.written) == 3
        assert stat.S_IMODE((tmp_path / str(_JSON_REL)).stat().st_mode) == 0o600
        assert stat.S_IMODE((tmp_path / str(_TOML_REL)).stat().st_mode) == 0o600
        assert stat.S_IMODE((tmp_path / str(_PLAIN_REL)).stat().st_mode) == 0o644
        assert check_config_drift(plan, root, fs, managed_dirs=(_MANAGED_DIR,)).has_drift is False

        # 3. Trigger MODIFIED + MODE_CHANGED + MALFORMED_EXISTING + ORPHAN simultaneously
        (tmp_path / str(_JSON_REL)).write_text('{"mcpServers": {}}\n', encoding="utf-8")
        os.chmod(tmp_path / str(_JSON_REL), 0o600)
        (tmp_path / str(_TOML_REL)).write_text("not = [valid toml\n", encoding="utf-8")
        os.chmod(tmp_path / str(_TOML_REL), 0o600)
        os.chmod(tmp_path / str(_PLAIN_REL), 0o600)
        (tmp_path / str(_ORPHAN_REL)).write_text("orphan\n", encoding="utf-8")

        d1 = check_config_drift(plan, root, fs, managed_dirs=(_MANAGED_DIR,))
        kinds = {str(e.rel_path): e.kind for e in d1.entries}
        assert kinds == {
            str(_JSON_REL): DriftKind.MODIFIED,
            str(_TOML_REL): DriftKind.MALFORMED_EXISTING,
            str(_PLAIN_REL): DriftKind.MODE_CHANGED,
            str(_ORPHAN_REL): DriftKind.ORPHAN,
        }

        # 4. Trigger SYMLINK_REJECTED
        (tmp_path / str(_PLAIN_REL)).unlink()
        (tmp_path / str(_PLAIN_REL)).symlink_to(tmp_path / str(_ORPHAN_REL))
        d2 = check_config_drift(plan, root, fs, managed_dirs=(_MANAGED_DIR,))
        assert {str(e.rel_path): e.kind for e in d2.entries}[str(_PLAIN_REL)] is (
            DriftKind.SYMLINK_REJECTED
        )

        # 5. Repair symlink + remove orphan -> full convergence + zero leftover temp files
        (tmp_path / str(_PLAIN_REL)).unlink()
        (tmp_path / str(_ORPHAN_REL)).unlink()
        r2 = execute_config_plan(plan, root, fs, force=True)
        assert r2.error is None
        assert check_config_drift(plan, root, fs, managed_dirs=(_MANAGED_DIR,)).has_drift is False
        assert not list((tmp_path / "managed").glob("*.tmp"))
    finally:
        fs.close_root(root)


# ---------------------------------------------------------------------------
# 2. Structural TOML Ownership & Smuggling Tests ([OPUS-6])
# ---------------------------------------------------------------------------


def test_toml_structural_ownership_preserves_unmanaged_and_rejects_smuggling() -> None:
    """Reject multiline marker smuggling and trailing keys; preserve unmanaged tables [OPUS-6]."""
    strategy = OwnedTomlTables(
        kind="owned_toml_tables",
        managed_tables=(RawMcpServerKey("github"),),
        max_mode=0o600,
    )
    managed_payload = {
        "github": {
            "command": "github-mcp-server",
            "args": ["stdio"],
            "env": {"GITHUB_TOKEN": "${GITHUB_PERSONAL_ACCESS_TOKEN}"},
            "tools": {
                "delete_repository": {"approval_mode": "prompt"},
                "search_code": {"approval_mode": "approve"},
            },
        }
    }

    # 1. Preserves unmanaged top-level keys, unmanaged servers, other tables, and comments
    existing = (
        b"# Top user comment\n"
        b'model = "gpt-5"\n'
        b"\n"
        b"[mcp_servers.custom]\n"
        b'command = "my-custom-server"\n'
        b'args = ["--keep"]\n'
        b"\n"
        b"[other]\n"
        b"retries = 3 # keep inline comment\n"
        b"\n"
        b"[mcp_servers.github]\n"
        b'command = "stale-old-bin"\n'
        b"\n"
        b"[mcp_servers.github.tools.stale_tool]\n"
        b'approval_mode = "approve"\n'
    )

    merged = apply_owned_toml_tables(existing, managed_payload, strategy)
    text = merged.decode("utf-8")
    assert "\r" not in text
    assert "# BEGIN ARTAGON MCP PERMISSIONS" not in text
    assert "# END ARTAGON MCP PERMISSIONS" not in text
    assert "# policy: deny" not in text
    assert "# Top user comment" in text
    assert "retries = 3 # keep inline comment" in text

    parsed = tomllib.loads(text)
    assert parsed["model"] == "gpt-5"
    assert parsed["other"] == {"retries": 3}
    assert parsed["mcp_servers"]["custom"] == {
        "command": "my-custom-server",
        "args": ["--keep"],
    }
    assert parsed["mcp_servers"]["github"]["command"] == "github-mcp-server"
    assert "stale_tool" not in parsed["mcp_servers"]["github"]["tools"]
    assert parsed["mcp_servers"]["github"]["tools"]["search_code"]["approval_mode"] == "approve"
    assert (
        parsed["mcp_servers"]["github"]["tools"]["delete_repository"]["approval_mode"] == "prompt"
    )

    # 2. Reject fake END/BEGIN markers smuggled inside multiline strings
    smuggled_cases = (
        'note = """\n# END ARTAGON MCP PERMISSIONS\n"""\n',
        "note = '''\n# BEGIN ARTAGON MCP PERMISSIONS\n'''\n",
        "[other]\n# BEGIN ARTAGON MCP PERMISSIONS\nval = 1\n",
    )
    for bad_toml in smuggled_cases:
        with pytest.raises(DomainError) as exc_info:
            apply_owned_toml_tables(bad_toml.encode("utf-8"), managed_payload, strategy)
        assert exc_info.value.exit_code is ExitCode.IO_CONFIG
        assert exc_info.value.reason_code is ReasonCode.TOML_OWNERSHIP_ERROR

    # 3. Reject ambiguous trailing keys appended to managed server or tool tables
    trailing_cases = (
        '[mcp_servers.github]\ncommand = "old"\nmodel = "gpt-5"\n',
        '[mcp_servers.github.tools.search_code]\napproval_mode = "approve"\nextra_flag = true\n',
        'mcp_servers.github.command = "dotted"\n',
        'mcp_servers = { github = { command = "inline" } }\n',
        "[[mcp_servers]]\nname = 'bad'\n",
        "[mcp_servers.github\nbroken syntax\n",
    )
    for bad_toml in trailing_cases:
        with pytest.raises(DomainError) as exc_info:
            apply_owned_toml_tables(bad_toml.encode("utf-8"), managed_payload, strategy)
        assert exc_info.value.exit_code is ExitCode.IO_CONFIG
        assert exc_info.value.reason_code is ReasonCode.TOML_OWNERSHIP_ERROR


# ---------------------------------------------------------------------------
# 3. 0o600 Clamping, CAS Conflict, RefuseOverwrite & JSONC Refusal ([OPUS-11,15])
# ---------------------------------------------------------------------------


def test_jsonc_refusal_mode_clamping_refuse_overwrite_and_cas_conflict(tmp_path: Path) -> None:
    """Verify jsonc refusal, 0o600 clamping across strategies, RefuseOverwrite, and CAS."""
    json_strategy = AdditiveJsonObject(
        kind="additive_json_object",
        managed_key_path=("mcpServers",),
        max_mode=0o600,
    )
    for rel, kind in (("opencode.jsonc", "json"), ("config.json", "jsonc")):
        with pytest.raises(DomainError) as exc_info:
            apply_additive_json_merge(
                b'{"mcpServers": {}}\n',
                {"qmd": {"command": "qmd"}},
                json_strategy,
                rel_path=rel,
                target_kind="jsonc" if kind == "jsonc" else "json",
            )
        assert exc_info.value.exit_code is ExitCode.IO_CONFIG
        assert exc_info.value.reason_code is ReasonCode.JSONC_MERGE_UNSUPPORTED

    # Additive JSON preserves unmanaged top-level & sibling servers
    merged_json = apply_additive_json_merge(
        b'{"theme": "dark", "mcpServers": {"keep": {"command": "keep"}}}\n',
        {"new": {"command": "new"}},
        json_strategy,
    )
    parsed_json = json.loads(merged_json.decode("utf-8"))
    assert parsed_json["theme"] == "dark"
    assert set(parsed_json["mcpServers"].keys()) == {"keep", "new"}

    # Real-disk 0o600 clamping when existing files start at 0o644
    fs = DirFdFilesystemAdapter()
    root = fs.open_root(tmp_path, writable=True)
    try:
        root_id = PinnedRootId.from_identity(root.root_id)
        (tmp_path / "user.json").write_text('{"mcpServers": {}}\n', encoding="utf-8")
        os.chmod(tmp_path / "user.json", 0o644)
        (tmp_path / "codex.toml").write_text("", encoding="utf-8")
        os.chmod(tmp_path / "codex.toml", 0o644)
        (tmp_path / "locked.json").write_text('{"init": 1}\n', encoding="utf-8")
        os.chmod(tmp_path / "locked.json", 0o644)

        plan = ConfigPlan.from_files(
            (
                PlannedFile(
                    destination=WriteDestination(
                        harness=HarnessId.CLAUDE,
                        surface="mcp",
                        scope=UserScope(kind="user"),
                        rel_path=RawSafeRelPath("user.json"),
                        root_id=root_id,
                    ),
                    operations=(json_strategy,),
                    content='{"mcpServers": {"a": {"url": "https://example.invalid"}}}\n',
                    preview_content="{}\n",
                    is_secret_bearing=True,
                ),
                PlannedFile(
                    destination=WriteDestination(
                        harness=HarnessId.CODEX,
                        surface="mcp",
                        scope=UserScope(kind="user"),
                        rel_path=RawSafeRelPath("codex.toml"),
                        root_id=root_id,
                    ),
                    operations=(
                        OwnedTomlTables(
                            kind="owned_toml_tables",
                            managed_tables=(RawMcpServerKey("a"),),
                            max_mode=0o600,
                        ),
                    ),
                    content='[mcp_servers.a]\nurl = "https://example.invalid"\n',
                    preview_content="",
                    is_secret_bearing=True,
                ),
            )
        )
        rep = execute_config_plan(plan, root, fs)
        assert rep.error is None
        assert stat.S_IMODE((tmp_path / "user.json").stat().st_mode) == 0o600
        assert stat.S_IMODE((tmp_path / "codex.toml").stat().st_mode) == 0o600

        # RefuseOverwrite fails without force, succeeds with force and clamps to 0o600
        refuse_plan = ConfigPlan.from_files(
            (
                PlannedFile(
                    destination=WriteDestination(
                        harness=HarnessId.CLAUDE,
                        surface="mcp",
                        scope=UserScope(kind="user"),
                        rel_path=RawSafeRelPath("locked.json"),
                        root_id=root_id,
                    ),
                    operations=(RefuseOverwrite(kind="refuse_overwrite", mode=0o600),),
                    content='{"init": 2}\n',
                    preview_content='{"init": 2}\n',
                    is_secret_bearing=True,
                ),
            )
        )
        denied = execute_config_plan(refuse_plan, root, fs, force=False)
        assert denied.error is not None
        assert denied.error.exit_code is ExitCode.IO_CONFIG
        assert denied.error.reason_code is ReasonCode.OVERWRITE_REFUSED

        forced = execute_config_plan(refuse_plan, root, fs, force=True)
        assert forced.error is None
        assert stat.S_IMODE((tmp_path / "locked.json").stat().st_mode) == 0o600

        # CAS conflict when snapshot predates a concurrent modification
        stale_snap = ExistingFileSnapshot(
            rel_path=RawSafeRelPath("locked.json"),
            exists=True,
            content=b'{"init": 1}\n',
            mode=0o600,
            ino=1,
            mtime_ns=1,
        )
        cas_plan = ConfigPlan.from_files(
            (
                PlannedFile(
                    destination=WriteDestination(
                        harness=HarnessId.CLAUDE,
                        surface="mcp",
                        scope=UserScope(kind="user"),
                        rel_path=RawSafeRelPath("locked.json"),
                        root_id=root_id,
                    ),
                    operations=(OwnedReplace(kind="owned_replace", mode=0o600),),
                    content='{"init": 3}\n',
                    preview_content='{"init": 3}\n',
                    is_secret_bearing=True,
                ),
            )
        )
        cas_rep = execute_config_plan(
            cas_plan,
            root,
            fs,
            expected_snapshots={RawSafeRelPath("locked.json"): stale_snap},
        )
        assert cas_rep.error is not None
        assert cas_rep.error.exit_code is ExitCode.IO_CONFIG
        assert cas_rep.error.reason_code is ReasonCode.CAS_CONFLICT
    finally:
        fs.close_root(root)


# ---------------------------------------------------------------------------
# 4. Redacted Drift Diff & Loader Validation Canaries ([OPUS-5,7,8])
# ---------------------------------------------------------------------------


def test_redacted_drift_canaries_and_zero_leak_loader_errors(tmp_path: Path) -> None:
    """Zero secret leakage in drift diffs, malformed secret files, and loader ValidationErrors."""
    canaries = (
        "CANARY_ENV_TOKEN_ALPHA_9911",
        "CANARY_HDR_TOKEN_BETA_8822",
        "CANARY_ARG_TOKEN_GAMMA_7733",
        "CANARY_URL_QUERY_DELTA_6644",
        "CANARY_MALFORMED_EPSILON_5555",
    )
    fs = InMemoryFilesystemFake()
    root = fs.open_root(tmp_path, writable=True)
    root_id = PinnedRootId.from_identity(root.root_id)

    # Seed existing Codex TOML with secrets in env, http_headers, args, and URL query
    fs.add_file(
        tmp_path,
        ".codex/config.toml",
        (
            "[mcp_servers.github]\n"
            'command = "github-mcp-server"\n'
            f'args = ["--token={canaries[2]}"]\n'
            "[mcp_servers.github.env]\n"
            f'MY_CUSTOM_VAR = "{canaries[0]}"\n'
            "\n"
            "[mcp_servers.api]\n"
            f'url = "https://mcp.example.com/v1?api_key={canaries[3]}"\n'
            f'http_headers = {{ "X-Secret" = "{canaries[1]}" }}\n'
        ).encode(),
        mode=0o600,
    )
    # Seed malformed secret JSON containing a secret canary
    fs.add_file(
        tmp_path,
        ".claude.json",
        f'{{"broken": "{canaries[4]}"\n'.encode(),
        mode=0o600,
    )

    plan = ConfigPlan.from_files(
        (
            PlannedFile(
                destination=WriteDestination(
                    harness=HarnessId.CODEX,
                    surface="mcp",
                    scope=UserScope(kind="user"),
                    rel_path=RawSafeRelPath(".codex/config.toml"),
                    root_id=root_id,
                ),
                operations=(
                    OwnedTomlTables(
                        kind="owned_toml_tables",
                        managed_tables=(RawMcpServerKey("github"), RawMcpServerKey("api")),
                        max_mode=0o600,
                    ),
                ),
                content='[mcp_servers.github]\ncommand = "github-mcp-server"\n',
                preview_content="",
                is_secret_bearing=True,
            ),
            PlannedFile(
                destination=WriteDestination(
                    harness=HarnessId.CLAUDE,
                    surface="mcp",
                    scope=UserScope(kind="user"),
                    rel_path=RawSafeRelPath(".claude.json"),
                    root_id=root_id,
                ),
                operations=(
                    AdditiveJsonObject(
                        kind="additive_json_object",
                        managed_key_path=("mcpServers",),
                        max_mode=0o600,
                    ),
                ),
                content='{"mcpServers": {}}\n',
                preview_content='{"mcpServers": {}}\n',
                is_secret_bearing=True,
            ),
        )
    )
    report = check_config_drift(plan, root, fs)
    serialized = json.dumps(report.to_dict(), sort_keys=True)
    for canary in canaries:
        assert canary not in serialized, f"Secret canary leaked in drift output: {canary}"
    by_path = {str(e.rel_path): e for e in report.entries}
    assert by_path[".codex/config.toml"].kind is DriftKind.MODIFIED
    assert by_path[".codex/config.toml"].diff is None
    assert (
        by_path[".codex/config.toml"].actual_sha256 != by_path[".codex/config.toml"].expected_sha256
    )
    assert by_path[".claude.json"].kind is DriftKind.MALFORMED_EXISTING
    assert by_path[".claude.json"].diff is None
    assert by_path[".claude.json"].actual_sha256 is not None
    assert by_path[".claude.json"].expected_sha256 is not None

    # Loader ValidationError projection masks map keys & invalid union tags [OPUS-7]
    tag_canary = "CANARY_BAD_TRANSPORT_TAG_4444"
    bad_bundle = tmp_path / "bad_bundle.yaml"
    bad_bundle.write_text(
        f"servers:\n  context7:\n    transport: {tag_canary}\n    url: https://example.invalid\n",
        encoding="utf-8",
    )
    with pytest.raises(DomainError) as exc_info:
        load_mcp_bundle(bad_bundle)
    assert exc_info.value.exit_code is ExitCode.VALIDATION
    assert exc_info.value.reason_code is ReasonCode.VALIDATION_FAILED
    err_json = json.dumps(exc_info.value.to_dict())
    assert tag_canary not in err_json
    assert "context7" not in err_json

    bad_policy = tmp_path / "bad_policy.json"
    bad_policy.write_text('{"preset": "not-a-preset"}\n', encoding="utf-8")
    with pytest.raises(DomainError) as pol_err:
        load_mcp_policy(bad_policy)
    assert pol_err.value.exit_code is ExitCode.VALIDATION

    bad_servers = tmp_path / "bad_servers.json"
    bad_servers.write_text(
        json.dumps({"servers": {"url": {"transport": tag_canary}}}) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(DomainError) as srv_err:
        load_mcp_servers_map(bad_servers)
    assert tag_canary not in json.dumps(srv_err.value.to_dict())


# ---------------------------------------------------------------------------
# 5. Trust Gate ([OPUS-2]), Antigravity Wire Compat ([SOL-8, OPUS-16]) & Zero Downcasts ([SOL-12])
# ---------------------------------------------------------------------------


def test_project_stdio_trust_gate_antigravity_projection_and_zero_downcasts(tmp_path: Path) -> None:
    """Enforce trust_project_stdio_mcp, Antigravity lossy filter refusal, and zero downcasts."""
    catalog = load_tool_groups_catalog()
    assert BUNDLED_SHELL_CATALOG.read_bytes() == CANONICAL_REPO_CATALOG.read_bytes()

    stdio_servers = pmap_from(
        {
            RawMcpServerKey("ast-grep"): StdioMcpServer(
                transport="stdio",
                command=RawMcpCommandStr("ast-grep-mcp"),
                args=(RawMcpArgStr("--project-local"),),
            )
        }
    )
    http_servers = pmap_from(
        {
            RawMcpServerKey("context7"): StreamableHttpMcpServer(
                transport="http",
                url="http://127.0.0.1:8090/servers/context7/mcp",
            )
        }
    )

    # 1. ProjectScope + StdioMcpServer denied without trust_project_stdio_mcp
    untrusted_ctx = build_app_context(
        fs=InMemoryFilesystemFake(),
        env=FrozenEnvFake(home=tmp_path),
        git=StaticGitFake(),
        trust_project_stdio_mcp=False,
    )
    with pytest.raises(DomainError) as trust_err:
        sync_mcp(
            target_root=tmp_path,
            scope=ProjectScope(kind="project"),
            servers=stdio_servers,
            policy=McpPolicySpec(),
            catalog=catalog,
            ctx=untrusted_ctx,
        )
    assert trust_err.value.exit_code is ExitCode.TRUST_DENIED
    assert trust_err.value.reason_code is ReasonCode.STDIO_MCP_TRUST_REQUIRED

    # 2. HTTP-only ProjectScope succeeds WITHOUT trust_project_stdio_mcp
    http_res = sync_mcp(
        target_root=tmp_path,
        scope=ProjectScope(kind="project"),
        servers=http_servers,
        policy=McpPolicySpec(),
        catalog=catalog,
        ctx=untrusted_ctx,
    )
    assert http_res.report.written

    # 3. ProjectScope + StdioMcpServer succeeds WITH trust_project_stdio_mcp=True
    trusted_ctx = build_app_context(
        fs=InMemoryFilesystemFake(),
        env=FrozenEnvFake(home=tmp_path),
        git=StaticGitFake(),
        trust_project_stdio_mcp=True,
    )
    stdio_res = sync_mcp(
        target_root=tmp_path,
        scope=ProjectScope(kind="project"),
        servers=stdio_servers,
        policy=McpPolicySpec(),
        catalog=catalog,
        ctx=trusted_ctx,
    )
    assert stdio_res.report.written

    # 4. Antigravity honors VersionPin.mcp_wire_compat ("serverUrl") and rejects lossy widening
    agy_profile = HARNESS_REGISTRY[HarnessId.ANTIGRAVITY]
    assert agy_profile.version_pin.mcp_wire_compat == "serverUrl"
    lossy_servers = pmap_from(
        {
            RawMcpServerKey("context7"): StreamableHttpMcpServer(
                transport="http",
                url="http://127.0.0.1:8090/servers/context7/mcp",
                tool_filter=McpToolFilter(
                    enabled_tools=(RawMcpToolPattern("read_*"),),
                    disabled_tools=(RawMcpToolPattern("read_secret"),),
                ),
            )
        }
    )
    with pytest.raises(DomainError) as lossy_err:
        sync_mcp(
            target_root=tmp_path,
            scope=UserScope(kind="user"),
            servers=lossy_servers,
            policy=McpPolicySpec(),
            catalog=catalog,
            ctx=trusted_ctx,
            providers=(HarnessId.ANTIGRAVITY,),
        )
    assert lossy_err.value.exit_code is ExitCode.POLICY
    assert lossy_err.value.reason_code is ReasonCode.LOSSY_TOOL_FILTER

    # 5. All 6 emitters conform to ConfigMergeEmitter[McpEmitSpec] with ZERO isinstance downcasts
    root_id = PinnedRootId(dev=1, ino=1, canonical_root=str(tmp_path))
    emit_spec = McpEmitSpec(
        scope=UserScope(kind="user"),
        servers=http_servers,
        root_id=root_id,
    )
    for provider in ACTIVE_MCP_TARGETS:
        emitter: ConfigMergeEmitter[McpEmitSpec] = get_mcp_emitter(provider)
        ops = emitter.plan(emit_spec, {}, PermissionView())
        assert ops

    for mod_name in ("_planner.py", "pipeline.py"):
        src_path = PACKAGE_ROOT / "src" / "artagon_agent_gen" / "shell" / "mcp" / mod_name
        tree = ast.parse(src_path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "isinstance"
                and len(node.args) == 2
            ):
                arg_src = ast.unparse(node.args[1])
                assert "Emitter" not in arg_src, f"Forbidden emitter downcast in {mod_name}"


# ---------------------------------------------------------------------------
# 6. Vendored JSON Schema Validation & Golden v1 Parity Tests
# ---------------------------------------------------------------------------


def _build_golden_global_v2_bundle() -> McpBundleSpec:
    return McpBundleSpec(
        scope=UserScope(kind="user"),
        providers=ACTIVE_MCP_TARGETS,
        servers=pmap_from(
            {
                RawMcpServerKey("agent-mail"): StreamableHttpMcpServer(
                    transport="http",
                    url="http://127.0.0.1:8765/mcp/",
                    bearer_token_env_var=RawEnvVarName("AGENT_MAIL_TOKEN"),
                    timeouts=McpTimeouts(startup_timeout_sec=30),
                ),
                RawMcpServerKey("context7"): StreamableHttpMcpServer(
                    transport="http",
                    url="http://127.0.0.1:8090/servers/context7/mcp",
                    timeouts=McpTimeouts(startup_timeout_sec=120, tool_timeout_sec=60),
                ),
                RawMcpServerKey("claude-code-docs"): StreamableHttpMcpServer(
                    transport="http",
                    url="https://code.claude.com/docs/mcp",
                ),
                RawMcpServerKey("github"): StdioMcpServer(
                    transport="stdio",
                    command=RawMcpCommandStr("github-mcp-server"),
                    args=(RawMcpArgStr("stdio"),),
                    env=pmap_from(
                        {
                            RawEnvVarName("GITHUB_TOKEN"): EnvRefValue(
                                kind="env_ref",
                                env_var=RawEnvVarName("GITHUB_PERSONAL_ACCESS_TOKEN"),
                            )
                        }
                    ),
                    timeouts=McpTimeouts(tool_timeout_sec=45),
                ),
                RawMcpServerKey("openai-docs"): StreamableHttpMcpServer(
                    transport="http",
                    url="https://developers.openai.com/mcp",
                ),
                RawMcpServerKey("github-docs"): StreamableHttpMcpServer(
                    transport="http",
                    url="https://api.githubcopilot.com/mcp/readonly",
                ),
            }
        ),
        policy=McpPolicySpec(
            include=(
                RawMcpServerKey("agent-mail"),
                RawMcpServerKey("context7"),
                RawMcpServerKey("github"),
                RawMcpServerKey("cli-docs"),
            ),
            preset=McpPolicyPreset.DEVELOPER,
            permissions=McpPermissionsSpec(
                providers=pmap_from(
                    {
                        HarnessId.CODEX: McpProviderPolicyOverride(
                            servers=pmap_from({RawMcpServerKey("context7"): McpAccessMode.ASK})
                        )
                    }
                )
            ),
        ),
    )


def _validate_all_emitted_files_against_vendored_schemas(
    out_dir: Path,
    *,
    is_project: bool,
) -> None:
    claude_cfg = ".mcp.json" if is_project else ".claude.json"
    claude_doc = cast(
        "dict[str, object]", json.loads((out_dir / claude_cfg).read_text(encoding="utf-8"))
    )
    _validate_instance(claude_doc, "claude/mcp-config.derived.schema.json", claude_cfg)

    copilot_cfg = ".mcp.json" if is_project else ".copilot/mcp-config.json"
    copilot_doc = cast(
        "dict[str, object]", json.loads((out_dir / copilot_cfg).read_text(encoding="utf-8"))
    )
    _validate_instance(copilot_doc, "copilot/mcp-config.derived.schema.json", copilot_cfg)

    kimi_doc = cast(
        "dict[str, object]",
        json.loads((out_dir / ".kimi-code/mcp.json").read_text(encoding="utf-8")),
    )
    _validate_instance(kimi_doc, "kimi/mcp-config.derived.schema.json", ".kimi-code/mcp.json")

    for toml_rel in (".codex/config.toml", ".grok/config.toml"):
        toml_text = (out_dir / toml_rel).read_text(encoding="utf-8")
        assert "\r" not in toml_text
        assert "request_timeout_ms" not in toml_text
        parsed_toml = tomllib.loads(toml_text)
        _validate_instance(
            {"mcp_servers": parsed_toml["mcp_servers"]},
            "codex/mcp-config-toml.derived.schema.json",
            toml_rel,
        )

    agy_rel = ".agents/mcp_config.json" if is_project else ".gemini/config/mcp_config.json"
    agy_doc = cast(
        "dict[str, dict[str, dict[str, object]]]",
        json.loads((out_dir / agy_rel).read_text(encoding="utf-8")),
    )
    for srv_name, entry in agy_doc["mcpServers"].items():
        if "command" in entry:
            assert "type" not in entry
            assert "serverUrl" not in entry
            _validate_instance(
                {
                    "name": srv_name,
                    "type": "stdio",
                    "command": entry["command"],
                    "args": entry.get("args", []),
                },
                "antigravity/mcp-stdio-server.source-derived.schema.json",
                f"agy:{srv_name}",
            )
        else:
            assert "serverUrl" in entry
            assert "type" not in entry
            assert "command" not in entry
            _validate_instance(
                {"name": srv_name, "type": "http", "url": entry["serverUrl"]},
                "antigravity/mcp-http-server.source-derived.schema.json",
                f"agy:{srv_name}",
            )


def test_global_multi_provider_golden_v1_parity_and_vendored_schema_validation(
    tmp_path: Path,
) -> None:
    """Validate emitted bytes against vendored schemas AND golden_v1/mcp_global_multi_provider."""
    bundle = _build_golden_global_v2_bundle()
    catalog = load_tool_groups_catalog()
    ctx = build_app_context(env=FrozenEnvFake(home=tmp_path), git=StaticGitFake())

    result = sync_mcp(
        target_root=tmp_path,
        scope=bundle.scope,
        servers=bundle.servers,
        policy=bundle.policy,
        catalog=catalog,
        ctx=ctx,
        providers=bundle.providers,
    )
    assert result.report.error is None
    assert len(result.report.written) == 7

    # 1. Exact byte-for-byte parity on all 5 JSON artifacts vs golden_v1
    golden_dir = GOLDEN_ROOT / "mcp_global_multi_provider"
    json_parity_pairs = (
        (".claude.json", "_dot_claude.json.golden"),
        (".claude/settings.json", "_dot_claude/settings.json.golden"),
        (".copilot/mcp-config.json", "_dot_copilot/mcp-config.json.golden"),
        (".gemini/config/mcp_config.json", "_dot_gemini/config/mcp_config.json.golden"),
        (".kimi-code/mcp.json", "_dot_kimi-code/mcp.json.golden"),
    )
    for actual_rel, golden_rel in json_parity_pairs:
        assert (tmp_path / actual_rel).read_bytes() == (golden_dir / golden_rel).read_bytes(), (
            f"Golden byte drift on {actual_rel}"
        )

    # 2. Exact tomllib semantic parity on Grok & Codex (without legacy markers / interpolated comments)
    assert tomllib.loads((tmp_path / ".grok/config.toml").read_text(encoding="utf-8")) == (
        tomllib.loads((golden_dir / "_dot_grok/config.toml.golden").read_text(encoding="utf-8"))
    )
    codex_text = (tmp_path / ".codex/config.toml").read_text(encoding="utf-8")
    assert "# BEGIN ARTAGON MCP PERMISSIONS" not in codex_text
    assert "# policy: deny" not in codex_text
    assert tomllib.loads(codex_text) == tomllib.loads(
        (golden_dir / "_dot_config/agents/config.toml.golden").read_text(encoding="utf-8")
    )

    # 3. Validate actual emitted bytes against all vendored provider JSON Schemas
    _validate_all_emitted_files_against_vendored_schemas(tmp_path, is_project=False)

    # 4. Validate emitted Kimi & Antigravity permission snippets against vendored schemas
    perms_out = print_mcp_permissions(
        policy=bundle.policy,
        servers=result.planned.effective_servers,
        catalog=catalog,
        trusted=True,
    )
    kimi_snip_parsed = tomllib.loads(perms_out.snippets[HarnessId.KIMI])
    _validate_instance(
        kimi_snip_parsed, "kimi/permission-rules.derived.schema.json", "kimi-snippet"
    )
    agy_data = render_agy_permission_snippet_data(perms_out.resolved[HarnessId.ANTIGRAVITY])
    for flt in agy_data["mcpServers"].values():
        assert not ("enabled_tools" in flt and "disabled_tools" in flt)

    # 5. Idempotency & read-only zero drift
    check_res = check_mcp(
        target_root=tmp_path,
        scope=bundle.scope,
        servers=bundle.servers,
        policy=bundle.policy,
        catalog=catalog,
        ctx=ctx,
        providers=bundle.providers,
    )
    assert check_res.clean is True
    assert check_res.exit_code is ExitCode.OK


def test_project_trusted_multi_provider_schemas_and_settings_golden_parity(
    tmp_path: Path,
) -> None:
    """Validate project-scope multi-provider outputs against vendored schemas & golden settings."""
    bundle = McpBundleSpec(
        scope=ProjectScope(kind="project", shared_permissions=False, trust_policy=True),
        providers=ACTIVE_MCP_TARGETS,
        servers=pmap_from(
            {
                RawMcpServerKey("serena"): StreamableHttpMcpServer(
                    transport="http",
                    url="http://127.0.0.1:9123/mcp",
                    timeouts=McpTimeouts(startup_timeout_sec=60),
                ),
                RawMcpServerKey("ast-grep"): StdioMcpServer(
                    transport="stdio",
                    command=RawMcpCommandStr("ast-grep-mcp"),
                    args=(RawMcpArgStr("--project-local"),),
                    cwd=RawSafeRelPath("src"),
                ),
                RawMcpServerKey("idea"): SseMcpServer(
                    transport="sse",
                    url="http://127.0.0.1:64342/sse",
                    headers=pmap_from(
                        {
                            RawMcpHeaderName("X-Client"): EnvRefValue(
                                kind="env_ref",
                                env_var=RawEnvVarName("ARTAGON_CLIENT_ID"),
                            )
                        }
                    ),
                ),
                RawMcpServerKey("context7"): StreamableHttpMcpServer(
                    transport="http",
                    url="http://127.0.0.1:8090/servers/context7/mcp",
                    timeouts=McpTimeouts(startup_timeout_ms=90000, tool_timeout_ms=45000),
                ),
                RawMcpServerKey("github"): StdioMcpServer(
                    transport="stdio",
                    command=RawMcpCommandStr("github-mcp-server"),
                    args=(RawMcpArgStr("stdio"),),
                    tool_filter=McpToolFilter(enabled_tools=(RawMcpToolPattern("*"),)),
                ),
            }
        ),
        policy=McpPolicySpec(
            include=(
                RawMcpServerKey("serena"),
                RawMcpServerKey("ast-grep"),
                RawMcpServerKey("idea"),
                RawMcpServerKey("context7"),
                RawMcpServerKey("github"),
            ),
            preset=McpPolicyPreset.DEVELOPER,
            permissions=McpPermissionsSpec(
                servers=pmap_from(
                    {
                        RawMcpServerKey("serena"): McpServerPolicy(
                            mode=McpAccessMode.READ_ONLY,
                            allow=(RawMcpToolPattern("find_symbol"),),
                            ask=(RawMcpToolPattern("replace_symbol_body"),),
                            deny=(RawMcpToolPattern("execute_shell_command"),),
                        ),
                        RawMcpServerKey("github"): McpServerPolicy(
                            mode=McpAccessMode.READ_ONLY,
                            allow=(RawMcpToolPattern("delete_repository"),),
                        ),
                    }
                ),
                providers=pmap_from(
                    {
                        HarnessId.CODEX: McpProviderPolicyOverride(
                            servers=pmap_from({RawMcpServerKey("github"): McpAccessMode.ASK})
                        )
                    }
                ),
            ),
        ),
    )
    catalog = load_tool_groups_catalog()
    ctx = build_app_context(
        env=FrozenEnvFake(home=tmp_path),
        git=StaticGitFake(),
        trust_project_stdio_mcp=True,
    )
    res = sync_mcp(
        target_root=tmp_path,
        scope=bundle.scope,
        servers=bundle.servers,
        policy=bundle.policy,
        catalog=catalog,
        ctx=ctx,
        providers=bundle.providers,
    )
    assert res.report.error is None
    assert len(res.report.written) == 6
    _validate_all_emitted_files_against_vendored_schemas(tmp_path, is_project=True)

    golden_settings = (
        GOLDEN_ROOT / "mcp_project_trusted" / "_dot_claude" / "settings.local.json.golden"
    )
    assert (tmp_path / ".claude/settings.local.json").read_bytes() == golden_settings.read_bytes()


# ---------------------------------------------------------------------------
# 7. Dual-Channel CLI Output, Color Env Immunity, Leaks & ExitCode.DRIFT=10
# ---------------------------------------------------------------------------


def test_mcp_cli_end_to_end_drift_exit_10_leak_exit_3_and_color_immunity(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify hardened Typer app, ExitCode.DRIFT=10, HOME_PATH_LEAK=3, and color-free JSON."""
    assert mcp_app.pretty_exceptions_enable is False
    assert mcp_app.pretty_exceptions_show_locals is False
    assert mcp_app.rich_markup_mode is None
    assert mcp_app._add_completion is False

    # 1. Dual-channel output & stderr-only structlog
    emit_json({"ok": True, "value": 1})
    logger = get_stderr_logger("test_v2_mcp_shell")
    logger.info("stderr_audit_event", canary="LOG_STDERR_ONLY")
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"ok": True, "value": 1}
    assert "LOG_STDERR_ONLY" not in captured.out
    assert "LOG_STDERR_ONLY" in captured.err
    assert escape_markup("[red]unsafe[/red]") == r"\[red]unsafe\[/red]"
    emit_domain_error(
        OutputFormat.TEXT,
        "mcp sync",
        DomainError(
            "[red]bad[/red]",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        ),
    )
    err_cap = capsys.readouterr()
    assert err_cap.out == ""
    assert "[red]bad[/red]" in err_cap.err

    # 2. CliRunner end-to-end: init -> sync -> check(0) -> drift(10) -> leak(3) -> print-perms -> schema
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / ".serena").mkdir()
    (proj / ".serena" / "project.yml").write_text("name: demo\n", encoding="utf-8")
    (proj / "sgconfig.yml").write_text("ruleDirs: [rules]\n", encoding="utf-8")
    (proj / "pom.xml").write_text("<project/>\n", encoding="utf-8")
    runner = CliRunner()

    init_ok = runner.invoke(
        mcp_app, ["init", "--project", str(proj), "--detect", "--format", "json"]
    )
    assert init_ok.exit_code == int(ExitCode.OK), init_ok.output
    init_data = json.loads(init_ok.stdout)
    assert {"serena", "ast-grep", "idea", "context7"} <= set(init_data["policy"]["include"])

    # Overwrite refused without --force (ExitCode.IO_CONFIG = 5)
    init_dup = runner.invoke(mcp_app, ["init", "--project", str(proj), "--format", "json"])
    assert init_dup.exit_code == int(ExitCode.IO_CONFIG)
    assert json.loads(init_dup.stdout)["reason_code"] == ReasonCode.OVERWRITE_REFUSED.value

    # Write a v2 project bundle with stdio server
    spec_path = tmp_path / "project-bundle.yaml"
    spec_path.write_text(
        "schema_version: mcp-sync/v1\n"
        "scope:\n"
        "  kind: project\n"
        "  trust_policy: true\n"
        "providers: [claude, codex, agy, kimi, copilot, grok]\n"
        "servers:\n"
        "  context7:\n"
        "    transport: http\n"
        "    url: http://127.0.0.1:8090/servers/context7/mcp\n"
        "  ast-grep:\n"
        "    transport: stdio\n"
        "    command: ast-grep-mcp\n"
        "    args: [--project-local]\n"
        "policy:\n"
        "  include: [context7, ast-grep]\n"
        "  preset: read-only\n",
        encoding="utf-8",
    )

    # Denied without --allow-project-stdio-mcp (ExitCode.TRUST_DENIED = 6)
    denied = runner.invoke(
        mcp_app, ["sync", "--spec", str(spec_path), "--project", str(proj), "--format", "json"]
    )
    assert denied.exit_code == int(ExitCode.TRUST_DENIED)
    assert json.loads(denied.stdout)["reason_code"] == ReasonCode.STDIO_MCP_TRUST_REQUIRED.value

    # Dry-run with literal secret in UserScope redacts preview cleanly
    secret_spec = tmp_path / "user-secret.json"
    user_bundle = McpBundleSpec(
        scope=UserScope(kind="user"),
        allow_literal_secrets=True,
        providers=(HarnessId.CLAUDE, HarnessId.CODEX),
        servers=pmap_from(
            {
                RawMcpServerKey("github"): StdioMcpServer(
                    transport="stdio",
                    command=RawMcpCommandStr("github-mcp-server"),
                    env=pmap_from(
                        {
                            RawEnvVarName("GITHUB_TOKEN"): LiteralSecretValue(
                                kind="literal_secret",
                                value=SecretStr("ghp_DRYRUN_CANARY_SECRET_123456"),
                            )
                        }
                    ),
                )
            }
        ),
    )
    secret_spec.write_text(
        json.dumps(
            {
                "scope": {"kind": "user"},
                "allow_literal_secrets": True,
                "providers": ["claude", "codex"],
                "servers": {
                    "github": {
                        "transport": "stdio",
                        "command": "github-mcp-server",
                        "env": {
                            "GITHUB_TOKEN": {
                                "kind": "literal_secret",
                                "value": "ghp_DRYRUN_CANARY_SECRET_123456",
                            }
                        },
                    }
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    _ = user_bundle
    staging = tmp_path / "nonexistent-staging"
    dry_res = runner.invoke(
        mcp_app,
        [
            "sync",
            "--spec",
            str(secret_spec),
            "--output-root",
            str(staging),
            "--dry-run",
            "--format",
            "json",
        ],
    )
    assert dry_res.exit_code == int(ExitCode.OK)
    assert "ghp_DRYRUN_CANARY_SECRET_123456" not in dry_res.stdout
    assert "<redacted>" in dry_res.stdout
    assert not staging.exists()

    # Sync with --allow-project-stdio-mcp succeeds -> check exits 0
    synced = runner.invoke(
        mcp_app,
        [
            "sync",
            "--spec",
            str(spec_path),
            "--project",
            str(proj),
            "--allow-project-stdio-mcp",
            "--format",
            "json",
        ],
    )
    assert synced.exit_code == int(ExitCode.OK), synced.output
    clean = runner.invoke(
        mcp_app,
        [
            "check",
            "--spec",
            str(spec_path),
            "--project",
            str(proj),
            "--allow-project-stdio-mcp",
            "--format",
            "json",
        ],
    )
    assert clean.exit_code == int(ExitCode.OK)
    assert json.loads(clean.stdout)["clean"] is True

    # Introduce drift -> mcp check exits 10 (ExitCode.DRIFT)
    (proj / ".mcp.json").write_text('{"mcpServers": {}}\n', encoding="utf-8")
    drifted = runner.invoke(
        mcp_app,
        [
            "check",
            "--spec",
            str(spec_path),
            "--project",
            str(proj),
            "--allow-project-stdio-mcp",
            "--format",
            "json",
        ],
    )
    assert drifted.exit_code == int(ExitCode.DRIFT)
    drift_json = json.loads(drifted.stdout)
    assert drift_json["ok"] is False
    assert drift_json["reason_code"] == ReasonCode.DRIFT_DETECTED.value

    # Home-path leak in --ci mode -> ExitCode.POLICY (3) + HOME_PATH_LEAK
    (proj / ".mcp.json").write_text(
        '{"mcpServers": {"bad": {"command": "/Users/alice/bin/mcp"}}}\n', encoding="utf-8"
    )
    leaked = runner.invoke(
        mcp_app,
        [
            "check",
            "--spec",
            str(spec_path),
            "--project",
            str(proj),
            "--allow-project-stdio-mcp",
            "--ci",
            "--format",
            "json",
        ],
    )
    assert leaked.exit_code == int(ExitCode.POLICY)
    assert json.loads(leaked.stdout)["reason_code"] == ReasonCode.HOME_PATH_LEAK.value

    # Git-tracked leak scan via GitPort fake (non-CI mode)
    fake_fs = InMemoryFilesystemFake()
    fake_fs.add_file(
        proj, ".mcp.json", b'{"mcpServers": {"x": {"command": "/Users/bob/srv"}}}\n', mode=0o600
    )
    git_ctx = build_app_context(
        fs=fake_fs,
        env=FrozenEnvFake(home=Path("/Users/bob")),
        git=StaticGitFake(
            worktree_roots=frozenset({proj}),
            tracked_by_root={proj: (RawSafeRelPath(".mcp.json"),)},
        ),
        trust_project_stdio_mcp=True,
    )
    git_check = check_mcp(
        target_root=proj,
        scope=ProjectScope(kind="project"),
        servers=pmap_from({}),
        policy=McpPolicySpec(),
        catalog=load_tool_groups_catalog(),
        ctx=git_ctx,
        ci_mode=False,
    )
    assert git_check.exit_code is ExitCode.POLICY
    assert RawSafeRelPath(".mcp.json") in git_check.home_path_leaks

    # print-permissions & schema scopes
    pp = runner.invoke(mcp_app, ["print-permissions", "--spec", str(spec_path), "--format", "json"])
    assert pp.exit_code == int(ExitCode.OK)
    pp_doc = json.loads(pp.stdout)
    assert set(pp_doc["snippets"].keys()) == {"kimi", "antigravity", "copilot", "grok"}

    for scope_name in ("bundle", "policy", "tool-groups"):
        schema_out = tmp_path / f"v2-{scope_name}.schema.json"
        sc = runner.invoke(mcp_app, ["schema", "--scope", scope_name, "-o", str(schema_out)])
        assert sc.exit_code == int(ExitCode.OK)
        schema_doc = json.loads(schema_out.read_text(encoding="utf-8"))
        jsonschema.Draft202012Validator.check_schema(schema_doc)
    assert json.loads(export_mcp_schema("bundle")) == export_mcp_schema_dict("bundle")

    # Direct init_mcp_policy via InMemoryFilesystemFake (global + project)
    fake_init_fs = InMemoryFilesystemFake()
    fake_ctx = build_app_context(
        fs=fake_init_fs,
        env=FrozenEnvFake(home=tmp_path),
        git=StaticGitFake(),
    )
    init_res = init_mcp_policy(
        target_root=tmp_path,
        scope=UserScope(kind="user"),
        ctx=fake_ctx,
        preset=McpPolicyPreset.STRICT,
    )
    assert init_res.rel_path == RawSafeRelPath(".config/artagon/mcp-global-policy.json")
    assert init_res.report.written == (init_res.rel_path,)

    # Subprocess pipe test: ANSI-free JSON stdout under FORCE_COLOR=1 & NO_COLOR=1 [ASTRA-11]
    probe_code = (
        "import sys; from artagon_agent_gen.cli.commands.mcp import mcp_app; "
        "mcp_app(args=sys.argv[1:], prog_name='mcp', standalone_mode=False)"
    )
    for env_override in (
        {"FORCE_COLOR": "1"},
        {"NO_COLOR": "1"},
        {"FORCE_COLOR": "1", "NO_COLOR": "1"},
    ):
        env = {**os.environ, **env_override, "PYTHONPATH": str(PACKAGE_ROOT / "src")}
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                probe_code,
                "print-permissions",
                "--spec",
                str(spec_path),
                "--format",
                "json",
            ],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        assert "\x1b" not in proc.stdout
        parsed_pipe = json.loads(proc.stdout)
        assert parsed_pipe["ok"] is True


def test_text_mode_cli_and_edge_cases_across_mergers_loaders_and_emitters(
    tmp_path: Path,
) -> None:
    """Exercise text CLI outputs, nested JSON merge, strict loader guards, and provider edge cases."""
    runner = CliRunner()
    proj = tmp_path / "text-proj"
    proj.mkdir()

    # 1. Text-mode CLI flows: init (--dry-run + write), sync (--dry-run + write), check (ok + drift),
    #    print-permissions, schema (stdout), and CLI validation errors
    assert runner.invoke(mcp_app, ["init", "--project", str(proj), "--dry-run"]).exit_code == 0
    assert (
        runner.invoke(
            mcp_app, ["init", "--project", str(proj), "--provider", "claude,codex"]
        ).exit_code
        == 0
    )

    servers_file = tmp_path / "servers.json"
    servers_file.write_text(
        json.dumps(
            {
                "servers": {
                    "context7": {
                        "transport": "http",
                        "url": "http://127.0.0.1:8090/servers/context7/mcp",
                        "timeouts": {"requestTimeoutMs": 20000},
                        "tool_filter": {"enabled_tools": ["query-docs"]},
                    }
                }
            }
        )
        + "\n",
        encoding="utf-8",
    )
    loaded_srvs = load_mcp_servers_map(servers_file)
    assert RawMcpServerKey("context7") in loaded_srvs

    sync_dry = runner.invoke(
        mcp_app,
        [
            "sync",
            "--project",
            str(proj),
            "--servers",
            str(servers_file),
            "--provider",
            "claude,codex,agy,kimi,copilot,grok",
            "--dry-run",
        ],
    )
    assert sync_dry.exit_code == int(ExitCode.OK), sync_dry.output
    assert "[dry-run]" in sync_dry.stdout

    sync_real = runner.invoke(
        mcp_app,
        [
            "sync",
            "--project",
            str(proj),
            "--servers",
            str(servers_file),
            "--provider",
            "claude,codex,agy,kimi,copilot,grok",
        ],
    )
    assert sync_real.exit_code == int(ExitCode.OK), sync_real.output
    assert "[written]" in sync_real.stdout

    # Clean check text + drifted check text (exit 10)
    assert runner.invoke(
        mcp_app, ["check", "--project", str(proj), "--servers", str(servers_file)]
    ).exit_code == int(ExitCode.OK)
    (proj / ".mcp.json").write_text('{"mcpServers": {}}\n', encoding="utf-8")
    drift_text = runner.invoke(
        mcp_app, ["check", "--project", str(proj), "--servers", str(servers_file)]
    )
    assert drift_text.exit_code == int(ExitCode.DRIFT)

    # Text print-permissions and stdout schema
    pp_text = runner.invoke(
        mcp_app, ["print-permissions", "--project", str(proj), "--servers", str(servers_file)]
    )
    assert pp_text.exit_code == int(ExitCode.OK)
    assert "Kimi Code CLI" in pp_text.stdout
    schema_stdout = runner.invoke(mcp_app, ["schema", "--scope", "policy"])
    assert schema_stdout.exit_code == int(ExitCode.OK)
    assert json.loads(schema_stdout.stdout)["title"] == "ArtagonMcpPolicySpec"

    # CLI validation errors (--global + --project, --spec + --policy, bad provider/preset)
    assert runner.invoke(mcp_app, ["init", "--global", "--project", str(proj)]).exit_code == 2
    assert (
        runner.invoke(mcp_app, ["init", "--project", str(proj), "--preset", "bogus"]).exit_code == 2
    )
    assert (
        runner.invoke(mcp_app, ["init", "--project", str(proj), "--provider", "bogus"]).exit_code
        == 2
    )
    assert (
        runner.invoke(
            mcp_app,
            ["sync", "--spec", str(servers_file), "--policy", str(proj / ".mcp-policy.json")],
        ).exit_code
        == 2
    )

    # 2. Nested JSON merge + error branches (invalid UTF-8, CRLF, duplicate key, non-object root)
    nested_strat = AdditiveJsonObject(
        kind="additive_json_object",
        managed_key_path=("outer", "inner"),
        preserve_unmanaged=False,
        sort_keys=True,
    )
    nested_out = json.loads(
        apply_additive_json_merge(
            b'{"outer": {"inner": {"old": 1}}}\n', {"new": 2}, nested_strat
        ).decode()
    )
    assert nested_out == {"outer": {"inner": {"new": 2}}}
    for bad_raw in (b"\xff\xfe", b'{"a": 1}\r\n', b'{"a": 1, "a": 2}\n', b"[1, 2]\n"):
        with pytest.raises(DomainError) as j_err:
            apply_additive_json_merge(bad_raw, {"k": 1}, nested_strat)
        assert j_err.value.exit_code is ExitCode.IO_CONFIG

    # 3. Loader error branches (duplicate YAML key, non-string key, CRLF, unsupported ext, env catalog)
    dup_yaml = tmp_path / "dup.yaml"
    dup_yaml.write_text("a: 1\na: 2\n", encoding="utf-8")
    with pytest.raises(DomainError) as y_err:
        load_mcp_policy(dup_yaml)
    assert y_err.value.reason_code is ReasonCode.SCHEMA_PARSE_ERROR

    nonstr_yaml = tmp_path / "nonstr.yaml"
    nonstr_yaml.write_text("123: value\n", encoding="utf-8")
    with pytest.raises(DomainError):
        load_mcp_policy(nonstr_yaml)

    crlf_json = tmp_path / "crlf.json"
    crlf_json.write_bytes(b'{"preset": "strict"}\r\n')
    with pytest.raises(DomainError):
        load_mcp_policy(crlf_json)

    bad_ext = tmp_path / "policy.txt"
    bad_ext.write_text("hello\n", encoding="utf-8")
    with pytest.raises(DomainError):
        load_mcp_policy(bad_ext)

    missing_file = tmp_path / "does-not-exist.json"
    with pytest.raises(DomainError) as miss_err:
        load_mcp_bundle(missing_file)
    assert miss_err.value.exit_code is ExitCode.IO_CONFIG

    cat_copy = tmp_path / "custom-groups.json"
    cat_copy.write_bytes(BUNDLED_SHELL_CATALOG.read_bytes())
    env_with_cat = FrozenEnvFake(values={"MCP_TOOL_GROUPS_PATH": str(cat_copy)}, home=tmp_path)
    assert load_tool_groups_catalog(env=env_with_cat).schema_version == 1
    assert load_tool_groups_catalog(explicit_path=cat_copy).schema_version == 1

    # 4. Codex permissions-only update preserving existing server fields + Claude disabledMcpjsonServers
    perm_only_dir = tmp_path / "perm-only"
    perm_only_dir.mkdir()
    (perm_only_dir / ".codex").mkdir()
    (perm_only_dir / ".codex" / "config.toml").write_text(
        '[mcp_servers.context7]\nurl = "http://127.0.0.1:8090/servers/context7/mcp"\n',
        encoding="utf-8",
    )
    (perm_only_dir / ".claude").mkdir()
    (perm_only_dir / ".claude" / "settings.local.json").write_text(
        json.dumps(
            {
                "disabledMcpjsonServers": ["context7"],
                "permissions": {"deny": ["mcp__context7__query-docs"]},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    ctx_perm = build_app_context(env=FrozenEnvFake(home=tmp_path), git=StaticGitFake())
    perm_res = sync_mcp(
        target_root=perm_only_dir,
        scope=ProjectScope(kind="project", shared_permissions=False, trust_policy=True),
        servers=pmap_from({}),
        policy=McpPolicySpec(
            include=(RawMcpServerKey("context7"),), preset=McpPolicyPreset.READ_ONLY
        ),
        catalog=load_tool_groups_catalog(),
        ctx=ctx_perm,
        providers=(HarnessId.CLAUDE, HarnessId.CODEX),
    )
    assert any("disabledMcpjsonServers" in w for w in perm_res.planned.warnings)
    codex_parsed = tomllib.loads((perm_only_dir / ".codex/config.toml").read_text(encoding="utf-8"))
    assert (
        codex_parsed["mcp_servers"]["context7"]["url"]
        == "http://127.0.0.1:8090/servers/context7/mcp"
    )
    assert (
        codex_parsed["mcp_servers"]["context7"]["tools"]["query-docs"]["approval_mode"] == "approve"
    )


def test_additional_branch_coverage_for_emitters_toml_and_cli_helpers(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Cover disabled_tools, enabled=False, standalone copilot, permission views, and error paths."""
    from artagon_agent_gen.cli.output import print_stderr_line, print_stdout_line
    from artagon_agent_gen.shell.mcp._shared import build_permission_view

    print_stdout_line("plain [stdout] line")
    print_stderr_line("plain [stderr] line")
    out_cap = capsys.readouterr()
    assert "plain [stdout] line" in out_cap.out
    assert "plain [stderr] line" in out_cap.err

    # build_permission_view + print_mcp_permissions user-scope project-only server refusal
    catalog = load_tool_groups_catalog()
    perms = print_mcp_permissions(
        policy=McpPolicySpec(preset=McpPolicyPreset.READ_ONLY),
        servers=("github",),
        catalog=catalog,
        trusted=True,
        providers=(
            HarnessId.CLAUDE,
            HarnessId.CODEX,
            HarnessId.KIMI,
            HarnessId.ANTIGRAVITY,
            HarnessId.COPILOT,
            HarnessId.GROK,
        ),
    )
    pv = build_permission_view(perms.resolved[HarnessId.CLAUDE])
    assert pv.allow
    assert pv.ask
    assert pv.deny
    assert build_permission_view(None) == PermissionView()
    assert HarnessId.CLAUDE not in perms.snippets
    assert HarnessId.CODEX not in perms.snippets

    with pytest.raises(DomainError) as user_pol_err:
        print_mcp_permissions(
            policy=McpPolicySpec(preset=McpPolicyPreset.READ_ONLY),
            servers=("serena",),
            catalog=catalog,
            trusted=True,
            scope=UserScope(kind="user"),
        )
    assert user_pol_err.value.exit_code is ExitCode.POLICY

    # disabled_tools + enabled=False across Agy, Kimi, Codex, Grok, and standalone Copilot
    disabled_srv = pmap_from(
        {
            RawMcpServerKey("github"): StdioMcpServer(
                transport="stdio",
                command=RawMcpCommandStr("github-mcp-server"),
                enabled=False,
                tool_filter=McpToolFilter(disabled_tools=(RawMcpToolPattern("delete_file"),)),
            )
        }
    )
    ctx = build_app_context(
        fs=InMemoryFilesystemFake(),
        env=FrozenEnvFake(home=tmp_path),
        git=StaticGitFake(),
        trust_project_stdio_mcp=True,
    )
    res_cop = sync_mcp(
        target_root=tmp_path,
        scope=ProjectScope(kind="project"),
        servers=disabled_srv,
        policy=McpPolicySpec(),
        catalog=catalog,
        ctx=ctx,
        providers=(
            HarnessId.COPILOT,
            HarnessId.ANTIGRAVITY,
            HarnessId.KIMI,
            HarnessId.CODEX,
            HarnessId.GROK,
        ),
    )
    assert res_cop.report.error is None
    assert len(res_cop.report.written) == 5

    # TOML merge: empty existing + rescued trailing comments + managed_tables mismatch error
    strat = OwnedTomlTables(
        kind="owned_toml_tables",
        managed_tables=(RawMcpServerKey("github"),),
    )
    assert apply_owned_toml_tables(b"", {}, strat) == b""
    with_unmanaged = (
        b'[mcp_servers.github]\ncommand = "old"\n\n# Section comment\n[other]\nval = 1\n'
    )
    merged = apply_owned_toml_tables(
        with_unmanaged,
        {"github": {"command": "new", "enabled": False}},
        strat,
    )
    assert b"# Section comment" in merged
    assert tomllib.loads(merged.decode())["other"] == {"val": 1}

    with pytest.raises(DomainError) as unexp_err:
        apply_owned_toml_tables(None, {"unknown": {"command": "x"}}, strat)
    assert unexp_err.value.reason_code is ReasonCode.TOML_OWNERSHIP_ERROR

    # CLI check/print-permissions/schema error branches
    runner = CliRunner()
    assert runner.invoke(mcp_app, ["check", "--global", "--project", str(tmp_path)]).exit_code == 2
    assert runner.invoke(mcp_app, ["print-permissions", "--preset", "invalid"]).exit_code == 2
    assert (
        runner.invoke(mcp_app, ["schema", "-o", str(tmp_path / "missing_dir" / "s.json")]).exit_code
        == 5
    )
