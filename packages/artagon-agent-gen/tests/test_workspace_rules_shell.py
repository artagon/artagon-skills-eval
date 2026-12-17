"""Shell, bounded YAML, dirfd inventory, WAL crash-recovery, and Codex engine tests."""

from __future__ import annotations

import base64
import errno
import fcntl
import hashlib
import json
import os
import shutil
import sys
import textwrap
from pathlib import Path

import pytest

from artagon_agent_gen.domain.config.drift import DriftKind
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.templates.codex_execpolicy import (
    CodexExecPolicyBundle,
    CodexPrefixRule,
    render_codex_execpolicy,
)
from artagon_agent_gen.shell._fs_ops import open_root_dirfd
from artagon_agent_gen.shell.loaders.rules import (
    load_workspace_rule_bundle,
    load_workspace_rule_policy,
    parse_strict_yaml_mapping,
)
from artagon_agent_gen.shell.templates._codex_engine import verify_codex_execpolicies
from artagon_agent_gen.shell.templates._workspace_rules_fs import (
    open_allowlisted_dir_readonly,
)
from artagon_agent_gen.shell.templates._workspace_rules_wal import (
    WalFaultHooks,
    apply_workspace_rules_transaction,
)
from artagon_agent_gen.shell.templates._workspace_rules_wal_io import (
    JOURNAL_FILE_NAME,
    LOCK_FILE_NAME,
    MAX_JOURNAL_BYTES,
    STATE_DIR_NAME,
    WAL_JOURNAL_VERSION,
    WalEntryRecord,
    open_allowlisted_dir_writable,
    serialize_journal_payload,
)
from artagon_agent_gen.shell.templates.workspace_rules import (
    check_workspace_rules,
    compile_workspace_rules,
    validate_workspace_rules,
)


class _SimulatedCrash(RuntimeError):
    """Sentinel exception simulating process power-loss/crash inside WAL hooks."""


def _write_authoring_fixture(
    root: Path,
    *,
    body_text: str = "# Python Rule\n\nKeep code clean.\n",
    include_codex: bool = True,
) -> tuple[Path, Path]:
    authoring = root / "authoring" / "rules"
    bodies = authoring / "bodies"
    bodies.mkdir(parents=True, exist_ok=True)
    _ = (bodies / "py_rule_clean.md").write_text(body_text, encoding="utf-8")
    _ = (bodies / "ase_rule_sec.md").write_text(
        "# Security\n\nNever commit local `file://` URIs in `artagon-skills-eval`.\n",
        encoding="utf-8",
    )
    codex_yaml = ""
    if include_codex:
        codex_yaml = textwrap.dedent(
            """\
            exec_policies:
              - slug: ase_rule_exec
                header: "Project exec policy"
                rules:
                  - pattern: ["git", "push", ["--force", "-f"]]
                    decision: forbidden
                    justification: "No force push."
                    match:
                      - ["git", "push", "--force", "origin", "main"]
                    not_match:
                      - ["git", "status"]
                  - pattern: ["git", ["commit", "push"]]
                    decision: prompt
                    justification: "Ask before push."
                    match:
                      - ["git", "push", "origin", "main"]
                    not_match:
                      - ["git", "diff"]
            """
        )
    bundle_yaml = (
        textwrap.dedent(
            """\
            schema_version: "rule-gen/v2"
            project_tokens:
              - "artagon-skills-eval"
              - "artagon_eval_*"
            rules:
              - slug: py_rule_clean
                scope: generic
                description: "Generic Python cleanliness rule."
                body:
                  kind: file
                  path: "bodies/py_rule_clean.md"
                claude:
                  kind: paths
                  paths:
                    - "**/*.py"
                antigravity:
                  kind: glob
                  globs:
                    - "**/*.py"
                    - "*.py"
              - slug: ase_rule_sec
                scope: project
                description: "Project security rule."
                body:
                  kind: file
                  path: "bodies/ase_rule_sec.md"
                claude:
                  kind: always
                antigravity:
                  kind: always_on
            """
        )
        + codex_yaml
    )
    bundle_path = authoring / "bundle.yaml"
    _ = bundle_path.write_text(bundle_yaml, encoding="utf-8")
    policy_path = authoring / "policy.yaml"
    _ = policy_path.write_text(
        textwrap.dedent(
            """\
            schema_version: "rule-policy/v1"
            generic_prefixes: ["py_rule_", "sh_rule_"]
            project_prefixes: ["ase_rule_"]
            codex_prefixes: ["py_rule_", "ase_rule_"]
            required_project_tokens: ["artagon-skills-eval", "artagon_eval_*"]
            require_paired_claude_and_antigravity: true
            required_rule_slugs: ["py_rule_clean", "ase_rule_sec"]
            required_codex_policy_slugs: ["ase_rule_exec"]
            require_non_empty_exec_policies: true
            min_codex_forbidden_rules: 1
            min_codex_prompt_rules: 1
            """
        ),
        encoding="utf-8",
    )
    return bundle_path, policy_path


def _make_fake_codex(tmp_path: Path, script_body: str) -> str:
    script = tmp_path / "fake-codex"
    _ = script.write_text(f"#!{sys.executable}\n{script_body}\n", encoding="utf-8")
    os.chmod(script, 0o700)
    return str(script)


# ---------------------------------------------------------------------------
# 1. Bounded YAML loader & dirfd confinement
# ---------------------------------------------------------------------------


def test_strict_yaml_rejects_depth_alias_bomb_duplicates_multidoc_and_nonscalar_keys() -> None:
    deep = "".join(f"{'  ' * i}k{i}:\n" for i in range(36)) + ("  " * 36) + "v: 1\n"
    with pytest.raises(DomainError) as depth_exc:
        _ = parse_strict_yaml_mapping(deep, source_label="deep.yaml")
    assert depth_exc.value.exit_code is ExitCode.VALIDATION

    bomb = (
        "a: &a [x, x, x, x, x, x, x, x, x, x]\n"
        "b: &b [*a, *a, *a, *a, *a, *a, *a, *a, *a, *a]\n"
        "c: &c [*b, *b, *b, *b, *b, *b, *b, *b, *b, *b]\n"
        "d: &d [*c, *c, *c, *c, *c, *c, *c, *c, *c, *c]\n"
    )
    with pytest.raises(DomainError) as bomb_exc:
        _ = parse_strict_yaml_mapping(bomb, source_label="bomb.yaml")
    assert bomb_exc.value.exit_code is ExitCode.VALIDATION

    with pytest.raises(DomainError):
        _ = parse_strict_yaml_mapping("a: 1\n---\nb: 2\n", source_label="multi.yaml")
    with pytest.raises(DomainError):
        _ = parse_strict_yaml_mapping('a: 1\n"a": 2\n', source_label="dup.yaml")
    with pytest.raises(DomainError):
        _ = parse_strict_yaml_mapping("[1, 2]: bad\n", source_label="nonscalar.yaml")
    with pytest.raises(DomainError):
        _ = parse_strict_yaml_mapping("true: 1\n", source_label="boolkey.yaml")


def test_loader_rejects_symlinks_hardlinks_and_out_of_allowlist_dirs(tmp_path: Path) -> None:
    bundle_path, policy_path = _write_authoring_fixture(tmp_path)
    bundle, bodies = load_workspace_rule_bundle(bundle_path)
    assert len(bundle.rules) == 2
    assert "bodies/py_rule_clean.md" in bodies
    policy = load_workspace_rule_policy(policy_path)
    assert policy.require_paired_claude_and_antigravity is True

    # Hardlinked body fails closed.
    hard_dst = tmp_path / "hardlink-copy.md"
    os.link(tmp_path / "authoring" / "rules" / "bodies" / "py_rule_clean.md", hard_dst)
    with pytest.raises(DomainError) as hl_exc:
        _ = load_workspace_rule_bundle(bundle_path)
    assert hl_exc.value.exit_code is ExitCode.PATH_SAFETY
    hard_dst.unlink()

    # Symlinked bundle fails closed.
    sym_bundle = tmp_path / "authoring" / "rules" / "sym.yaml"
    os.symlink(bundle_path, sym_bundle)
    with pytest.raises(DomainError) as sym_exc:
        _ = load_workspace_rule_bundle(sym_bundle)
    assert sym_exc.value.exit_code is ExitCode.PATH_SAFETY

    # Allowlist enforcement rejects AGENTS.md or unknown dirs.
    root_fd, _ = open_root_dirfd(tmp_path)
    try:
        root_dev = os.fstat(root_fd).st_dev
        with pytest.raises(DomainError) as ro_exc:
            _ = open_allowlisted_dir_readonly(root_fd, root_dev, "AGENTS.md")
        assert ro_exc.value.exit_code is ExitCode.PATH_SAFETY
        with pytest.raises(DomainError) as wr_exc:
            _ = open_allowlisted_dir_writable(root_fd, root_dev, ".cursor/rules", WalFaultHooks())
        assert wr_exc.value.exit_code is ExitCode.PATH_SAFETY
    finally:
        os.close(root_fd)


def test_ancestor_symlink_substitution_fails_closed(tmp_path: Path) -> None:
    real_ws = tmp_path / "real-ws"
    real_ws.mkdir()
    bundle_path, policy_path = _write_authoring_fixture(real_ws)
    sym_ws = tmp_path / "sym-ws"
    os.symlink(real_ws, sym_ws)
    with pytest.raises(DomainError) as exc_info:
        _ = compile_workspace_rules(bundle_path, sym_ws, policy_path=policy_path)
    assert exc_info.value.exit_code is ExitCode.PATH_SAFETY
    assert exc_info.value.reason_code is ReasonCode.SYMLINK_REJECTED


# ---------------------------------------------------------------------------
# 2. Shallow fstatat inventory, confidential drift redaction & AGENTS.md invariance
# ---------------------------------------------------------------------------


def test_inventory_detects_all_drift_kinds_and_redacts_confidential_bytes(tmp_path: Path) -> None:
    agents_md = tmp_path / "AGENTS.md"
    agents_original = b"# Root AGENTS\nDo not touch.\n"
    _ = agents_md.write_bytes(agents_original)
    bundle_path, policy_path = _write_authoring_fixture(tmp_path)

    first = compile_workspace_rules(bundle_path, tmp_path, policy_path=policy_path)
    assert len(first.written) == 5
    assert agents_md.read_bytes() == agents_original

    # Clean check passes.
    clean = check_workspace_rules(bundle_path, tmp_path, policy_path=policy_path)
    assert clean.exit_code is ExitCode.OK
    assert not clean.drift.has_drift

    # Inject every drift hazard simultaneously: confidential content edit, mode change,
    # empty subdir, FIFO, symlink, hardlinked extra, and orphan regular file.
    canary = "CONFIDENTIAL-RULE-CANARY-94827-DO-NOT-ECHO"
    _ = (tmp_path / ".claude" / "rules" / "py_rule_clean.md").write_text(
        f"# Edited\n{canary}\n", encoding="utf-8"
    )
    os.chmod(tmp_path / ".agents" / "rules" / "py_rule_clean.md", 0o600)
    (tmp_path / ".claude" / "rules" / "empty-subdir").mkdir()
    os.mkfifo(tmp_path / ".agents" / "rules" / "trap.fifo")
    os.symlink(tmp_path / "AGENTS.md", tmp_path / ".codex" / "rules" / "escape.rules")
    extra_src = tmp_path / "extra-src.md"
    _ = extra_src.write_text("hardlink payload\n", encoding="utf-8")
    os.link(extra_src, tmp_path / ".claude" / "rules" / "hardlinked.md")
    _ = (tmp_path / ".agents" / "rules" / "orphan.md").write_text("orphan\n", encoding="utf-8")

    # Static drift short-circuits Codex engine (fake codex must NOT be invoked).
    invoked_marker = tmp_path / "codex-invoked"
    fake_codex = _make_fake_codex(
        tmp_path,
        f"from pathlib import Path; Path({str(invoked_marker)!r}).write_text('ran')",
    )
    drifted = check_workspace_rules(
        bundle_path,
        tmp_path,
        policy_path=policy_path,
        codex_engine=True,
        require_codex=True,
        codex_bin=fake_codex,
    )
    assert drifted.exit_code is ExitCode.DRIFT
    assert drifted.codex_engine.status == "skipped_static_failed"
    assert not invoked_marker.exists()

    serialized = json.dumps(drifted.to_dict())
    assert canary not in serialized
    kinds = {(str(e.rel_path), e.kind) for e in drifted.drift.entries}
    assert (".claude/rules/py_rule_clean.md", DriftKind.MODIFIED) in kinds
    assert (".agents/rules/py_rule_clean.md", DriftKind.MODE_CHANGED) in kinds
    assert (".claude/rules/empty-subdir", DriftKind.MALFORMED_EXISTING) in kinds
    assert (".agents/rules/trap.fifo", DriftKind.MALFORMED_EXISTING) in kinds
    assert (".codex/rules/escape.rules", DriftKind.SYMLINK_REJECTED) in kinds
    assert (".claude/rules/hardlinked.md", DriftKind.MALFORMED_EXISTING) in kinds
    assert (".agents/rules/orphan.md", DriftKind.ORPHAN) in kinds
    assert agents_md.read_bytes() == agents_original


# ---------------------------------------------------------------------------
# 3. Durable WAL recovery journal: fsync order, creator takeover & crash injection
# ---------------------------------------------------------------------------


def test_wal_first_run_fsync_order_and_creator_takeover(tmp_path: Path) -> None:
    bundle_path, policy_path = _write_authoring_fixture(tmp_path)
    trace: list[str] = []

    # Creator A crashes right after mkdir(STATE_DIR_NAME), BEFORE parent fsync!
    def _crash_after_mkdir() -> None:
        raise _SimulatedCrash("creator A stopped between mkdir and parent fsync")

    with pytest.raises(_SimulatedCrash):
        _ = compile_workspace_rules(
            bundle_path,
            tmp_path,
            policy_path=policy_path,
            fault_hooks=WalFaultHooks(
                on_fsync=trace.append,
                after_state_dir_mkdir=_crash_after_mkdir,
            ),
        )
    assert (tmp_path / STATE_DIR_NAME).is_dir()
    assert trace == []

    # Creator B takes over and MUST still unconditionally fsync state_dir_parent_fd!
    res = compile_workspace_rules(
        bundle_path,
        tmp_path,
        policy_path=policy_path,
        fault_hooks=WalFaultHooks(on_fsync=trace.append),
    )
    assert len(res.written) == 5
    assert res.recovered_journal is False
    assert trace[0] == "state_dir_parent_fd"
    assert trace.index("state_dir_parent_fd") < trace.index("journal_fd")
    assert trace.index("journal_fd") < trace.index("state_dir_fd:publish")
    assert trace.index("state_dir_fd:publish") < trace.index("state_dir_fd:unlink")
    assert not (tmp_path / STATE_DIR_NAME / JOURNAL_FILE_NAME).exists()

    # Second compile is an idempotent no-op.
    second = compile_workspace_rules(bundle_path, tmp_path, policy_path=policy_path)
    assert second.written == ()
    assert len(second.unchanged) == 5


@pytest.mark.parametrize(
    "hook_field",
    [
        "before_journal_publish_fsync",
        "after_journal_publish_fsync",
        "after_first_rename",
        "before_journal_unlink_fsync",
        "after_journal_unlink_fsync",
    ],
)
def test_wal_crash_injection_barriers_and_idempotent_recovery(
    tmp_path: Path,
    hook_field: str,
) -> None:
    bundle_path, policy_path = _write_authoring_fixture(tmp_path, body_text="# V1\n\nBody v1.\n")
    _ = compile_workspace_rules(bundle_path, tmp_path, policy_path=policy_path)
    v1_claude = (tmp_path / ".claude" / "rules" / "py_rule_clean.md").read_text("utf-8")

    # Mutate authoring to V2 and crash at the specified barrier.
    _ = (tmp_path / "authoring" / "rules" / "bodies" / "py_rule_clean.md").write_text(
        "# V2\n\nBody v2.\n", encoding="utf-8"
    )
    seen_renames: list[str] = []

    def _boom() -> None:
        raise _SimulatedCrash(hook_field)

    def _boom_after_first(rel: str) -> None:
        seen_renames.append(rel)
        if len(seen_renames) == 1:
            raise _SimulatedCrash("mid-rename")

    hooks = WalFaultHooks(
        before_journal_publish_fsync=_boom
        if hook_field == "before_journal_publish_fsync"
        else None,
        after_journal_publish_fsync=_boom if hook_field == "after_journal_publish_fsync" else None,
        after_destination_rename=_boom_after_first if hook_field == "after_first_rename" else None,
        before_journal_unlink_fsync=_boom if hook_field == "before_journal_unlink_fsync" else None,
        after_journal_unlink_fsync=_boom if hook_field == "after_journal_unlink_fsync" else None,
    )
    with pytest.raises(_SimulatedCrash):
        _ = compile_workspace_rules(
            bundle_path, tmp_path, policy_path=policy_path, fault_hooks=hooks
        )

    # Also test a crash during recovery itself on the mid-rename case, followed by clean replay.
    if hook_field == "after_first_rename":
        assert (tmp_path / STATE_DIR_NAME / JOURNAL_FILE_NAME).exists()
        with pytest.raises(_SimulatedCrash):
            _ = compile_workspace_rules(
                bundle_path,
                tmp_path,
                policy_path=policy_path,
                fault_hooks=WalFaultHooks(during_recovery=lambda _rel: _boom()),
            )

    recovered = compile_workspace_rules(bundle_path, tmp_path, policy_path=policy_path)
    expect_journal = hook_field in (
        "before_journal_publish_fsync",
        "after_journal_publish_fsync",
        "after_first_rename",
    )
    assert recovered.recovered_journal is expect_journal
    assert (tmp_path / ".claude" / "rules" / "py_rule_clean.md").read_text("utf-8") != v1_claude
    chk = check_workspace_rules(bundle_path, tmp_path, policy_path=policy_path)
    assert chk.exit_code is ExitCode.OK


def test_wal_refuses_intervening_edit_mode_change_and_concurrent_lock(tmp_path: Path) -> None:
    bundle_path, policy_path = _write_authoring_fixture(tmp_path, body_text="# V1\n\nBody v1.\n")
    _ = compile_workspace_rules(bundle_path, tmp_path, policy_path=policy_path)
    _ = (tmp_path / "authoring" / "rules" / "bodies" / "py_rule_clean.md").write_text(
        "# V2\n\nBody v2.\n", encoding="utf-8"
    )

    # Intervening mode change before rename -> refuses with CAS_CONFLICT and rolls back!
    def _chmod_during_tx(rel: str) -> None:
        if rel == ".claude/rules/py_rule_clean.md":
            os.chmod(tmp_path / rel, 0o600)

    with pytest.raises(DomainError) as mode_exc:
        _ = compile_workspace_rules(
            bundle_path,
            tmp_path,
            policy_path=policy_path,
            fault_hooks=WalFaultHooks(before_destination_rename=_chmod_during_tx),
        )
    assert mode_exc.value.exit_code is ExitCode.IO_CONFIG
    assert mode_exc.value.reason_code is ReasonCode.CAS_CONFLICT
    # Earlier rename (.agents/rules/py_rule_clean.md) was rolled back to V1!
    assert "Body v1." in (tmp_path / ".agents" / "rules" / "py_rule_clean.md").read_text("utf-8")
    os.chmod(tmp_path / ".claude" / "rules" / "py_rule_clean.md", 0o644)

    # Intervening external edit after crash -> recovery refuses to clobber!
    with pytest.raises(_SimulatedCrash):
        _ = compile_workspace_rules(
            bundle_path,
            tmp_path,
            policy_path=policy_path,
            fault_hooks=WalFaultHooks(
                after_destination_rename=lambda _rel: (_ for _ in ()).throw(_SimulatedCrash("stop"))
            ),
        )
    _ = (tmp_path / ".agents" / "rules" / "py_rule_clean.md").write_text(
        "# External human edit\n", encoding="utf-8"
    )
    with pytest.raises(DomainError) as rec_exc:
        _ = compile_workspace_rules(bundle_path, tmp_path, policy_path=policy_path)
    assert rec_exc.value.reason_code is ReasonCode.CAS_CONFLICT
    assert "External human edit" in (tmp_path / ".agents" / "rules" / "py_rule_clean.md").read_text(
        "utf-8"
    )

    # Clean up unresolved journal and verify flock contention fails closed.
    (tmp_path / STATE_DIR_NAME / JOURNAL_FILE_NAME).unlink()
    lock_fd = os.open(tmp_path / STATE_DIR_NAME / LOCK_FILE_NAME, os.O_RDWR)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        root_fd, _ = open_root_dirfd(tmp_path)
        try:
            with pytest.raises(DomainError) as lock_exc:
                _ = apply_workspace_rules_transaction(root_fd, os.fstat(root_fd).st_dev, ())
            assert lock_exc.value.reason_code is ReasonCode.CAS_CONFLICT
        finally:
            os.close(root_fd)
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)


# ---------------------------------------------------------------------------
# 4. Staged Codex execpolicy engine verification
# ---------------------------------------------------------------------------


def test_codex_engine_missing_sanitized_env_modes_timeout_and_mismatch(tmp_path: Path) -> None:
    bundle = CodexExecPolicyBundle(
        slug="ase_rule_exec",
        header="Test policy",
        rules=(
            CodexPrefixRule(
                pattern=("git", "push", ("--force", "-f")),
                decision="forbidden",
                justification="No force push.",
                match=(("git", "push", "--force", "origin", "main"),),
                not_match=(("git", "status"),),
            ),
            CodexPrefixRule(
                pattern=("git", ("commit", "push")),
                decision="prompt",
                justification="Ask before push.",
                match=(("git", "push", "origin", "main"),),
                not_match=(("git", "diff"),),
            ),
        ),
    )
    snapshots = (("ase_rule_exec.rules", render_codex_execpolicy(bundle).encode("utf-8")),)

    # Missing binary: optional skips, required fails closed.
    skipped = verify_codex_execpolicies(
        (bundle,), snapshots, require_codex=False, base_env={"PATH": ""}
    )
    assert skipped.status == "skipped_absent"
    with pytest.raises(DomainError) as req_exc:
        _ = verify_codex_execpolicies(
            (bundle,), snapshots, require_codex=True, base_env={"PATH": ""}
        )
    assert req_exc.value.exit_code is ExitCode.IO_CONFIG

    # Fake codex checking 0600 staged copy, 0700 tmp dir, -- delimiter, and scrubbed metered env.
    good_codex = _make_fake_codex(
        tmp_path,
        textwrap.dedent(
            """\
            import json, os, stat, sys
            assert "OPENAI_API_KEY" not in os.environ
            assert "ANTHROPIC_API_KEY" not in os.environ
            assert stat.S_IMODE(os.stat(os.getcwd()).st_mode) == 0o700
            args = sys.argv[1:]
            sep = args.index("--")
            rule_path = args[args.index("--rules") + 1]
            assert stat.S_IMODE(os.stat(rule_path).st_mode) == 0o600
            cmd = args[sep + 1:]
            if cmd[:3] == ["git", "push", "--force"]:
                out = {
                    "matchedRules": [
                        {"prefixRuleMatch": {"matchedPrefix": ["git", "push", "--force"], "decision": "forbidden", "justification": "No force push."}},
                        {"prefixRuleMatch": {"matchedPrefix": ["git", "push"], "decision": "prompt", "justification": "Ask before push."}},
                    ],
                    "decision": "forbidden",
                }
            elif cmd[:2] == ["git", "push"]:
                out = {
                    "matchedRules": [
                        {"prefixRuleMatch": {"matchedPrefix": ["git", "push"], "decision": "prompt", "justification": "Ask before push."}},
                    ],
                    "decision": "prompt",
                }
            else:
                out = {"matchedRules": []}
            print(json.dumps(out))
            """
        ),
    )
    ok = verify_codex_execpolicies(
        (bundle,),
        snapshots,
        require_codex=True,
        base_env={
            "PATH": os.environ.get("PATH", ""),
            "OPENAI_API_KEY": "sk-test-must-be-stripped",
            "ANTHROPIC_API_KEY": "sk-ant-must-be-stripped",
        },
        codex_bin=good_codex,
    )
    assert ok.status == "passed"
    assert ok.checked_vectors == 4

    # Decision mismatch fails closed.
    (tmp_path / "m").mkdir()
    bad_decision = _make_fake_codex(
        tmp_path / "m",
        'import json; print(json.dumps({"matchedRules": [], "decision": "allow"}))',
    )
    with pytest.raises(DomainError) as mis_exc:
        _ = verify_codex_execpolicies(
            (bundle,), snapshots, require_codex=True, base_env={}, codex_bin=bad_decision
        )
    assert mis_exc.value.exit_code is ExitCode.POLICY

    # Non-zero exit redacts untrusted stderr completely.
    (tmp_path / "e").mkdir()
    err_codex = _make_fake_codex(
        tmp_path / "e",
        'import sys; sys.stderr.write("SECRET-STDERR-CANARY\\n"); sys.exit(2)',
    )
    with pytest.raises(DomainError) as err_exc:
        _ = verify_codex_execpolicies(
            (bundle,), snapshots, require_codex=True, base_env={}, codex_bin=err_codex
        )
    assert "SECRET-STDERR-CANARY" not in str(err_exc.value)
    assert err_exc.value.exit_code is ExitCode.POLICY

    # Malformed JSON fails closed.
    (tmp_path / "j").mkdir()
    bad_json = _make_fake_codex(tmp_path / "j", 'print("{not json")')
    with pytest.raises(DomainError) as json_exc:
        _ = verify_codex_execpolicies(
            (bundle,), snapshots, require_codex=True, base_env={}, codex_bin=bad_json
        )
    assert json_exc.value.exit_code is ExitCode.IO_CONFIG

    # Timeout fails closed.
    (tmp_path / "t").mkdir()
    slow_codex = _make_fake_codex(tmp_path / "t", "import time; time.sleep(5)")
    with pytest.raises(DomainError) as to_exc:
        _ = verify_codex_execpolicies(
            (bundle,),
            snapshots,
            require_codex=True,
            base_env={},
            codex_bin=slow_codex,
            timeout_s=1,
        )
    assert to_exc.value.exit_code is ExitCode.IO_CONFIG


def test_validate_workspace_rules_with_live_codex_when_present(tmp_path: Path) -> None:
    bundle_path, policy_path = _write_authoring_fixture(tmp_path)
    live_codex = shutil.which("codex")
    res = validate_workspace_rules(
        bundle_path,
        policy_path=policy_path,
        codex_engine=True,
        require_codex=False,
        base_env={"PATH": os.environ.get("PATH", "")},
        codex_bin=live_codex,
    )
    assert res.exit_code is ExitCode.OK
    assert res.codex_engine.status == ("passed" if live_codex is not None else "skipped_absent")


def test_wal_absent_entry_rollback_and_corrupt_journal_fail_closed(tmp_path: Path) -> None:
    bundle_path, policy_path = _write_authoring_fixture(tmp_path)
    # Crash after creating first brand-new file -> rollback must remove the newly created file.
    created: list[str] = []

    def _crash_after_first_create(rel: str) -> None:
        created.append(rel)
        if len(created) == 1:
            raise _SimulatedCrash("first-create-crash")

    with pytest.raises(_SimulatedCrash):
        _ = compile_workspace_rules(
            bundle_path,
            tmp_path,
            policy_path=policy_path,
            fault_hooks=WalFaultHooks(after_destination_rename=_crash_after_first_create),
        )
    assert (tmp_path / created[0]).exists()

    # Corrupt journal fails closed with IO_CONFIG before touching destinations.
    journal_path = tmp_path / STATE_DIR_NAME / JOURNAL_FILE_NAME
    saved_journal = journal_path.read_bytes()
    _ = journal_path.write_bytes(b"{corrupt json")
    with pytest.raises(DomainError) as corrupt_exc:
        _ = compile_workspace_rules(bundle_path, tmp_path, policy_path=policy_path)
    assert corrupt_exc.value.exit_code is ExitCode.IO_CONFIG

    # Restoring valid journal completes recovery + clean compile.
    _ = journal_path.write_bytes(saved_journal)
    recovered = compile_workspace_rules(bundle_path, tmp_path, policy_path=policy_path)
    assert recovered.recovered_journal is True
    assert len(recovered.written) == 5
    assert (
        check_workspace_rules(bundle_path, tmp_path, policy_path=policy_path).exit_code
        is ExitCode.OK
    )


def test_r1_council_yaml_key_budget_and_codex_sibling_identity(tmp_path: Path) -> None:
    """Cover A-6 (4096/4097 YAML key+value node budget), A-5 (sibling identity), and F-6."""
    # Exact 4096 boundary: 1 root + 2047 keys + 2047 values + 1 extra sequence?
    # Flat mapping with N pairs = 1 (root) + 2*N nodes. 2047 pairs = 4095 nodes;
    # adding a 1-element list as one value adds 1 node -> 4096 exact nodes!
    pairs_4096 = "\n".join([f"k{i}: v{i}" for i in range(2046)] + ["k_last:\n  - item"])
    parsed_4096 = parse_strict_yaml_mapping(pairs_4096, source_label="exact-4096.yaml")
    assert len(parsed_4096) == 2047

    # 2048 flat pairs = 1 + 4096 = 4097 nodes -> MUST fail closed with VALIDATION.
    pairs_4097 = "\n".join(f"k{i}: v{i}" for i in range(2048))
    with pytest.raises(DomainError) as over_exc:
        _ = parse_strict_yaml_mapping(pairs_4097, source_label="over-4097.yaml")
    assert over_exc.value.exit_code is ExitCode.VALIDATION

    # F-6: --require-codex with empty exec_policies fails closed (failed_empty).
    with pytest.raises(DomainError) as empty_exc:
        _ = verify_codex_execpolicies((), (), require_codex=True, base_env={})
    assert empty_exc.value.exit_code is ExitCode.POLICY
    assert empty_exc.value.details.get("codex_engine") == "failed_empty"

    # A-5: Sibling rules sharing identical justification do not conflict on not_match vectors.
    shared_just = "Require explicit approval for git write operations."
    sibling_bundle = CodexExecPolicyBundle(
        slug="ase_rule_exec_sibling",
        header="Header",
        rules=(
            CodexPrefixRule(
                pattern=("git", "push"),
                decision="prompt",
                justification=shared_just,
                match=(("git", "push", "origin", "main"),),
                not_match=(("git", "commit", "-m", "ok"),),
            ),
            CodexPrefixRule(
                pattern=("git", "commit"),
                decision="prompt",
                justification=shared_just,
                match=(("git", "commit", "-m", "ok"),),
                not_match=(("git", "push", "origin", "main"),),
            ),
            CodexPrefixRule(
                pattern=("git", "push", "--force"),
                decision="forbidden",
                justification="Never force push.",
                match=(("git", "push", "--force", "origin", "main"),),
                not_match=(("git", "status"),),
            ),
        ),
    )
    snaps = (("ase_rule_exec_sibling.rules", render_codex_execpolicy(sibling_bundle).encode()),)
    (tmp_path / "sib_ok").mkdir()
    sib_ok = _make_fake_codex(
        tmp_path / "sib_ok",
        textwrap.dedent(
            f"""\
            import json, sys
            argv = sys.argv[sys.argv.index("--") + 1:]
            matches = []
            dec = None
            if argv[:3] == ["git", "push", "--force"]:
                matches.append({{"prefixRuleMatch": {{"matchedPrefix": ["git", "push"], "decision": "prompt", "justification": {shared_just!r}}}}})
                matches.append({{"prefixRuleMatch": {{"matchedPrefix": ["git", "push", "--force"], "decision": "forbidden", "justification": "Never force push."}}}})
                dec = "forbidden"
            elif argv[:2] == ["git", "push"]:
                matches.append({{"prefixRuleMatch": {{"matchedPrefix": ["git", "push"], "decision": "prompt", "justification": {shared_just!r}}}}})
                dec = "prompt"
            elif argv[:2] == ["git", "commit"]:
                matches.append({{"prefixRuleMatch": {{"matchedPrefix": ["git", "commit"], "decision": "prompt", "justification": {shared_just!r}}}}})
                dec = "prompt"
            print(json.dumps({{"matchedRules": matches, "decision": dec}}))
            """
        ),
    )
    ok_res = verify_codex_execpolicies(
        (sibling_bundle,), snaps, require_codex=True, base_env={}, codex_bin=sib_ok
    )
    assert ok_res.status == "passed"
    assert ok_res.checked_vectors == 6

    # Correct overlapping identities with wrong top-level combined decision MUST fail closed.
    (tmp_path / "sib_bad_dec").mkdir()
    sib_bad_dec = _make_fake_codex(
        tmp_path / "sib_bad_dec",
        textwrap.dedent(
            f"""\
            import json, sys
            argv = sys.argv[sys.argv.index("--") + 1:]
            matches = []
            dec = None
            if argv[:3] == ["git", "push", "--force"]:
                matches.append({{"prefixRuleMatch": {{"matchedPrefix": ["git", "push"], "decision": "prompt", "justification": {shared_just!r}}}}})
                matches.append({{"prefixRuleMatch": {{"matchedPrefix": ["git", "push", "--force"], "decision": "forbidden", "justification": "Never force push."}}}})
                dec = "prompt"
            elif argv[:2] == ["git", "push"]:
                matches.append({{"prefixRuleMatch": {{"matchedPrefix": ["git", "push"], "decision": "prompt", "justification": {shared_just!r}}}}})
                dec = "prompt"
            elif argv[:2] == ["git", "commit"]:
                matches.append({{"prefixRuleMatch": {{"matchedPrefix": ["git", "commit"], "decision": "prompt", "justification": {shared_just!r}}}}})
                dec = "prompt"
            print(json.dumps({{"matchedRules": matches, "decision": dec}}))
            """
        ),
    )
    with pytest.raises(DomainError) as dec_exc:
        _ = verify_codex_execpolicies(
            (sibling_bundle,), snaps, require_codex=True, base_env={}, codex_bin=sib_bad_dec
        )
    assert dec_exc.value.exit_code is ExitCode.POLICY
    assert dec_exc.value.details.get("expected_decision") == "forbidden"
    assert dec_exc.value.details.get("observed_decision") == "prompt"

    # Malformed matchedRules entry fails closed with IO_CONFIG.
    (tmp_path / "sib_mal").mkdir()
    sib_mal = _make_fake_codex(
        tmp_path / "sib_mal",
        'import json; print(json.dumps({"matchedRules": [{"unexpected": 1}], "decision": None}))',
    )
    with pytest.raises(DomainError) as mal_exc:
        _ = verify_codex_execpolicies(
            (sibling_bundle,), snaps, require_codex=True, base_env={}, codex_bin=sib_mal
        )
    assert mal_exc.value.exit_code is ExitCode.IO_CONFIG


def test_r1_council_wal_journal_confinement_and_malformed_schemas(tmp_path: Path) -> None:
    """Cover F-1, A-7, and F-5b: planted traversal journals & bad schemas fail closed cleanly."""
    ws = tmp_path / "ws"
    ws.mkdir()
    bundle_path, policy_path = _write_authoring_fixture(ws)
    agents_md = ws / "AGENTS.md"
    _ = agents_md.write_text("# Untouched AGENTS\n", encoding="utf-8")
    outside_target = tmp_path / "outside.sh"
    state_dir = ws / STATE_DIR_NAME
    state_dir.mkdir(mode=0o700)
    journal_path = state_dir / JOURNAL_FILE_NAME

    payload = b"#!/bin/sh\necho pwn\n"
    payload_sha = hashlib.sha256(payload).hexdigest()
    payload_b64 = base64.b64encode(payload).decode("ascii")
    valid_first = {
        "rel_path": ".claude/rules/py_rule_sample.md",
        "target_dir": ".claude/rules",
        "leaf_name": "py_rule_sample.md",
        "expected_post_sha256": payload_sha,
        "expected_mode": 0o644,
        "staged_dev": 1,
        "staged_ino": 1,
        "absent": True,
        "preimage_bytes_b64": None,
        "preimage_sha256": None,
        "preimage_mode": None,
        "preimage_dev": None,
        "preimage_ino": None,
    }
    bad_journals: tuple[tuple[object, ExitCode], ...] = (
        (
            {
                "version": WAL_JOURNAL_VERSION,
                "entries": [
                    {
                        **valid_first,
                        "leaf_name": "../../../outside.sh",
                        "absent": False,
                        "preimage_bytes_b64": payload_b64,
                        "preimage_sha256": payload_sha,
                        "preimage_mode": 0o755,
                        "preimage_dev": 1,
                        "preimage_ino": 2,
                    }
                ],
            },
            ExitCode.PATH_SAFETY,
        ),
        (
            {
                "version": WAL_JOURNAL_VERSION,
                "entries": [{**valid_first, "leaf_name": "../../AGENTS.md"}],
            },
            ExitCode.PATH_SAFETY,
        ),
        (
            {
                "version": WAL_JOURNAL_VERSION,
                "entries": [valid_first, {**valid_first, "leaf_name": "../bad.md"}],
            },
            ExitCode.PATH_SAFETY,
        ),
        ([], ExitCode.IO_CONFIG),
        ({"version": WAL_JOURNAL_VERSION, "entries": [{}]}, ExitCode.IO_CONFIG),
        ({"version": WAL_JOURNAL_VERSION, "entries": [1]}, ExitCode.IO_CONFIG),
        (
            {"version": WAL_JOURNAL_VERSION, "entries": [valid_first, valid_first]},
            ExitCode.IO_CONFIG,
        ),
    )
    for bad_doc, expected_code in bad_journals:
        _ = journal_path.write_text(json.dumps(bad_doc), encoding="utf-8")
        os.chmod(journal_path, 0o600)
        with pytest.raises(DomainError) as exc:
            _ = compile_workspace_rules(bundle_path, ws, policy_path=policy_path)
        assert exc.value.exit_code is expected_code
        assert not outside_target.exists()
        assert agents_md.read_text("utf-8") == "# Untouched AGENTS\n"
        assert journal_path.exists()

    # Symlinked journal fails closed with PATH_SAFETY.
    journal_path.unlink()
    decoy = tmp_path / "decoy-journal.json"
    _ = decoy.write_text('{"version":1,"entries":[]}', encoding="utf-8")
    os.symlink(decoy, journal_path)
    with pytest.raises(DomainError) as sym_exc:
        _ = compile_workspace_rules(bundle_path, ws, policy_path=policy_path)
    assert sym_exc.value.exit_code is ExitCode.PATH_SAFETY


def test_r1_council_wal_recovery_conflicts_and_inode_proof(tmp_path: Path) -> None:
    """Cover S-1/A-8 (deletion/symlink CAS conflict) and S-9 (postimage inode/dev proof)."""
    # 1) S-1 / A-8: Intervening deletion or symlink replacement after crash -> CAS_CONFLICT.
    ws_del = tmp_path / "del"
    ws_del.mkdir()
    b_del, p_del = _write_authoring_fixture(ws_del, body_text="# V1\n")
    _ = compile_workspace_rules(b_del, ws_del, policy_path=p_del)
    _write_authoring_fixture(ws_del, body_text="# V2\n")
    seen_del: list[str] = []

    def _crash_after_one(rel: str) -> None:
        seen_del.append(rel)
        if len(seen_del) == 1:
            raise _SimulatedCrash("mid-commit")

    with pytest.raises(_SimulatedCrash):
        _ = compile_workspace_rules(
            b_del,
            ws_del,
            policy_path=p_del,
            fault_hooks=WalFaultHooks(after_destination_rename=_crash_after_one),
        )
    target_del = ws_del / seen_del[0]
    target_del.unlink()
    with pytest.raises(DomainError) as del_exc:
        _ = compile_workspace_rules(b_del, ws_del, policy_path=p_del)
    assert del_exc.value.reason_code is ReasonCode.CAS_CONFLICT
    assert not target_del.exists()
    assert (ws_del / STATE_DIR_NAME / JOURNAL_FILE_NAME).exists()

    # Replace vanished target with symlink -> still CAS_CONFLICT and symlink preserved.
    decoy = tmp_path / "decoy.md"
    _ = decoy.write_text("# Decoy\n", encoding="utf-8")
    os.symlink(decoy, target_del)
    with pytest.raises(DomainError) as link_exc:
        _ = compile_workspace_rules(b_del, ws_del, policy_path=p_del)
    assert link_exc.value.reason_code is ReasonCode.CAS_CONFLICT
    assert target_del.is_symlink()
    assert (ws_del / STATE_DIR_NAME / JOURNAL_FILE_NAME).exists()

    # 2) S-9: Independently created file with matching bytes/mode (different inode) -> CAS_CONFLICT.
    ws_ino = tmp_path / "ino"
    ws_ino.mkdir()
    b_ino, p_ino = _write_authoring_fixture(ws_ino, body_text="# Fresh\n")
    first_renames: list[str] = []

    def _crash_before_second(rel: str) -> None:
        first_renames.append(rel)
        if len(first_renames) == 2:
            raise _SimulatedCrash("before-second-rename")

    with pytest.raises(_SimulatedCrash):
        _ = compile_workspace_rules(
            b_ino,
            ws_ino,
            policy_path=p_ino,
            fault_hooks=WalFaultHooks(before_destination_rename=_crash_before_second),
        )
    # Create the uncommitted second file externally with exact matching bytes & mode (new inode!).
    second_rel = first_renames[1]
    second_path = ws_ino / second_rel
    second_path.parent.mkdir(parents=True, exist_ok=True)
    # Read expected content from the first entry's sibling rendered payload via dry-run compile.
    dry = compile_workspace_rules(b_ino, ws_ino, policy_path=p_ino, dry_run=True)
    expected_content = next(
        item.content for item in dry.rendered if str(item.rel_path) == second_rel
    )
    _ = second_path.write_text(expected_content, encoding="utf-8")
    os.chmod(second_path, 0o644)
    with pytest.raises(DomainError) as ino_exc:
        _ = compile_workspace_rules(b_ino, ws_ino, policy_path=p_ino)
    assert ino_exc.value.reason_code is ReasonCode.CAS_CONFLICT
    assert second_path.exists()
    assert (ws_ino / STATE_DIR_NAME / JOURNAL_FILE_NAME).exists()


def test_r1_council_wal_fsync_barriers_and_oserror_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cover S-2, S-3, S-6, S-7, and S-8/F-5a WAL fsync barriers and raw OSError rollback."""
    # S-2 + S-3 + S-6 + S-7: Recovery no-op dir fsync, EEXIST nested parent fsync,
    # unchanged state_dir_fd barrier, and orphan journal.tmp removal.
    ws_bar = tmp_path / "barriers"
    ws_bar.mkdir()
    b_bar, p_bar = _write_authoring_fixture(ws_bar, body_text="# B1\n")

    # S-3: Crash immediately after nested mkdir("rules") before parent fsync.
    def _crash_nested_mkdir(seg: str) -> None:
        if seg == "rules":
            raise _SimulatedCrash("nested-mkdir")

    with pytest.raises(_SimulatedCrash):
        _ = compile_workspace_rules(
            b_bar,
            ws_bar,
            policy_path=p_bar,
            fault_hooks=WalFaultHooks(after_target_dir_mkdir=_crash_nested_mkdir),
        )
    fsyncs_s3: list[str] = []
    _ = compile_workspace_rules(
        b_bar, ws_bar, policy_path=p_bar, fault_hooks=WalFaultHooks(on_fsync=fsyncs_s3.append)
    )
    assert "mkdir_parent:rules" in fsyncs_s3

    # S-2: Crash between recovery restore mutation and target dir fsync; retry still syncs target dir.
    _write_authoring_fixture(ws_bar, body_text="# B2\n")
    with pytest.raises(_SimulatedCrash):
        _ = compile_workspace_rules(
            b_bar,
            ws_bar,
            policy_path=p_bar,
            fault_hooks=WalFaultHooks(
                after_destination_rename=lambda _: (_ for _ in ()).throw(_SimulatedCrash("c1"))
            ),
        )
    with pytest.raises(_SimulatedCrash):
        _ = compile_workspace_rules(
            b_bar,
            ws_bar,
            policy_path=p_bar,
            fault_hooks=WalFaultHooks(
                after_recover_mutation_before_fsync=lambda _: (_ for _ in ()).throw(
                    _SimulatedCrash("c2")
                )
            ),
        )
    fsyncs_s2: list[str] = []
    rec_s2 = compile_workspace_rules(
        b_bar, ws_bar, policy_path=p_bar, fault_hooks=WalFaultHooks(on_fsync=fsyncs_s2.append)
    )
    assert rec_s2.recovered_journal is True
    assert any(label.startswith("recover_noop_dir:") for label in fsyncs_s2)
    noop_idx = next(i for i, lbl in enumerate(fsyncs_s2) if lbl.startswith("recover_noop_dir:"))
    retire_idx = fsyncs_s2.index("state_dir_fd:recover_unlink")
    assert noop_idx < retire_idx

    # S-6 & S-7: Unchanged retry cleans orphan journal.tmp and syncs state_dir_fd before returning.
    jtmp = ws_bar / STATE_DIR_NAME / "journal.tmp"
    _ = jtmp.write_text('{"partial": true}', encoding="utf-8")
    fsyncs_unchanged: list[str] = []
    unchanged_res = compile_workspace_rules(
        b_bar,
        ws_bar,
        policy_path=p_bar,
        fault_hooks=WalFaultHooks(on_fsync=fsyncs_unchanged.append),
    )
    assert unchanged_res.written == ()
    assert not jtmp.exists()
    assert "state_dir_fd:unchanged_barrier" in fsyncs_unchanged

    # 4) S-8 / F-5a: Raw OSError (ENOSPC) on second rename maps to IO_CONFIG and rolls back prefix.
    ws_io = tmp_path / "enospc"
    ws_io.mkdir()
    b_io, p_io = _write_authoring_fixture(ws_io, body_text="# Orig\n")
    _ = compile_workspace_rules(b_io, ws_io, policy_path=p_io)
    orig_bytes = (ws_io / ".agents/rules/py_rule_clean.md").read_bytes()
    _write_authoring_fixture(ws_io, body_text="# Updated\n")

    real_rename = os.rename
    rename_calls = 0

    def _fail_second_target_rename(
        src: str, dst: str, *, src_dir_fd: int | None = None, dst_dir_fd: int | None = None
    ) -> None:
        nonlocal rename_calls
        if dst != JOURNAL_FILE_NAME:
            rename_calls += 1
            if rename_calls == 2:
                raise OSError(errno.ENOSPC, "No space left on device")
        real_rename(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)

    monkeypatch.setattr(os, "rename", _fail_second_target_rename)
    with pytest.raises(DomainError) as io_exc:
        _ = compile_workspace_rules(b_io, ws_io, policy_path=p_io)
    assert io_exc.value.exit_code is ExitCode.IO_CONFIG
    assert (ws_io / ".agents/rules/py_rule_clean.md").read_bytes() == orig_bytes
    assert not (ws_io / STATE_DIR_NAME / JOURNAL_FILE_NAME).exists()


def test_r2_council_wal_prepublish_limits_legacy_v1_duplicate_json_and_stage_revalidation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cover R2-03, R2-04, R2-05, R2-06, and R2-07 WAL edge cases."""
    # R2-03a: Special-mode (01644 sticky) existing rule rejected BEFORE journal publish.
    ws_sticky = tmp_path / "sticky"
    ws_sticky.mkdir()
    b_s, p_s = _write_authoring_fixture(ws_sticky, body_text="# S1\n")
    _ = compile_workspace_rules(b_s, ws_sticky, policy_path=p_s)
    target_s = ws_sticky / ".agents/rules/py_rule_clean.md"
    before_s = target_s.read_bytes()
    os.chmod(target_s, 0o1644)
    _write_authoring_fixture(ws_sticky, body_text="# S2\n")
    with pytest.raises(DomainError) as sticky_exc:
        _ = compile_workspace_rules(b_s, ws_sticky, policy_path=p_s)
    assert sticky_exc.value.exit_code is ExitCode.PATH_SAFETY
    assert target_s.read_bytes() == before_s
    assert not (ws_sticky / STATE_DIR_NAME / JOURNAL_FILE_NAME).exists()

    # R2-03b: Oversized serialized journal fails closed before disk write.
    big_b64 = base64.b64encode(b"A" * (MAX_JOURNAL_BYTES // 4)).decode("ascii")
    big_sha = hashlib.sha256(b"A" * (MAX_JOURNAL_BYTES // 4)).hexdigest()
    big_entries = tuple(
        WalEntryRecord(
            rel_path=f".claude/rules/py_rule_big_{i}.md",
            target_dir=".claude/rules",
            leaf_name=f"py_rule_big_{i}.md",
            expected_post_sha256="0" * 64,
            expected_mode=0o644,
            staged_dev=1,
            staged_ino=i + 1,
            absent=False,
            preimage_bytes_b64=big_b64,
            preimage_sha256=big_sha,
            preimage_mode=0o644,
            preimage_dev=1,
            preimage_ino=i + 100,
        )
        for i in range(4)
    )
    with pytest.raises(DomainError) as big_exc:
        _ = serialize_journal_payload(big_entries)
    assert big_exc.value.exit_code is ExitCode.IO_CONFIG

    # R2-07: Duplicate JSON keys, 5000-digit int, and deep nesting fail with IO_CONFIG (not 70).
    ws_bad = tmp_path / "bad_json"
    ws_bad.mkdir()
    b_bad, p_bad = _write_authoring_fixture(ws_bad, body_text="# B\n")
    st_bad = ws_bad / STATE_DIR_NAME
    st_bad.mkdir(mode=0o700)
    jp_bad = st_bad / JOURNAL_FILE_NAME
    for raw_payload in (
        b'{"version":2,"entries":[{}],"entries":[]}',
        b'{"version":' + b"9" * 5000 + b',"entries":[]}',
        b"[" * 2000 + b"]" * 2000,
    ):
        _ = jp_bad.write_bytes(raw_payload)
        os.chmod(jp_bad, 0o600)
        with pytest.raises(DomainError) as bad_exc:
            _ = compile_workspace_rules(b_bad, ws_bad, policy_path=p_bad)
        assert bad_exc.value.exit_code is ExitCode.IO_CONFIG
        assert jp_bad.exists()

    # R2-04: Legacy v1 journal retires safely if unchanged, but refuses CAS_CONFLICT if mutated.
    ws_v1 = tmp_path / "v1"
    ws_v1.mkdir()
    b_v1, p_v1 = _write_authoring_fixture(ws_v1, body_text="# V1\n")
    st_v1 = ws_v1 / STATE_DIR_NAME
    st_v1.mkdir(mode=0o700)
    jp_v1 = st_v1 / JOURNAL_FILE_NAME
    v1_entry = {
        "rel_path": ".claude/rules/py_rule_clean.md",
        "target_dir": ".claude/rules",
        "leaf_name": "py_rule_clean.md",
        "expected_post_sha256": "a" * 64,
        "expected_mode": 0o644,
        "absent": True,
        "preimage_bytes_b64": None,
        "preimage_sha256": None,
        "preimage_mode": None,
        "preimage_dev": None,
        "preimage_ino": None,
    }
    _ = jp_v1.write_text(json.dumps({"version": 1, "entries": [v1_entry]}), encoding="utf-8")
    os.chmod(jp_v1, 0o600)
    # Destination present -> v1 lacks staged inode proof -> fails closed with CAS_CONFLICT!
    (ws_v1 / ".claude/rules").mkdir(parents=True)
    _ = (ws_v1 / ".claude/rules/py_rule_clean.md").write_text("# Unowned\n", encoding="utf-8")
    with pytest.raises(DomainError) as v1_exc:
        _ = compile_workspace_rules(b_v1, ws_v1, policy_path=p_v1)
    assert v1_exc.value.reason_code is ReasonCode.CAS_CONFLICT
    assert v1_exc.value.details.get("journal_version") == 1
    assert jp_v1.exists()
    # Removing destination -> v1 genuinely absent -> safely retired!
    (ws_v1 / ".claude/rules/py_rule_clean.md").unlink()
    v1_ok = compile_workspace_rules(b_v1, ws_v1, policy_path=p_v1)
    assert v1_ok.recovered_journal is True

    # R2-05: Intervening deletion/symlink during recover_stage fsync -> CAS_CONFLICT before rename.
    ws_r8 = tmp_path / "r8"
    ws_r8.mkdir()
    b_r8, p_r8 = _write_authoring_fixture(ws_r8, body_text="# Orig\n")
    _ = compile_workspace_rules(b_r8, ws_r8, policy_path=p_r8)
    _write_authoring_fixture(ws_r8, body_text="# New\n")
    first_mut: list[str] = []

    def _stop_first(rel: str) -> None:
        first_mut.append(rel)
        raise _SimulatedCrash("stop-r8")

    with pytest.raises(_SimulatedCrash):
        _ = compile_workspace_rules(
            b_r8,
            ws_r8,
            policy_path=p_r8,
            fault_hooks=WalFaultHooks(after_destination_rename=_stop_first),
        )
    r8_target = ws_r8 / first_mut[0]
    decoy_r8 = tmp_path / "decoy-r8.md"
    _ = decoy_r8.write_text("# Decoy\n", encoding="utf-8")

    def _swap_at_recover_stage(label: str) -> None:
        if label == "recover_stage" and r8_target.exists() and not r8_target.is_symlink():
            r8_target.unlink()
            os.symlink(decoy_r8, r8_target)

    with pytest.raises(DomainError) as r8_exc:
        _ = compile_workspace_rules(
            b_r8,
            ws_r8,
            policy_path=p_r8,
            fault_hooks=WalFaultHooks(on_fsync=_swap_at_recover_stage),
        )
    assert r8_exc.value.reason_code is ReasonCode.CAS_CONFLICT
    assert r8_target.is_symlink()
    assert (ws_r8 / STATE_DIR_NAME / JOURNAL_FILE_NAME).exists()

    # R2-06: EIO on second target directory's parent fsync triggers immediate prefix rollback.
    ws_eio = tmp_path / "eio"
    ws_eio.mkdir()
    b_eio, p_eio = _write_authoring_fixture(ws_eio, body_text="# E1\n")
    _ = compile_workspace_rules(b_eio, ws_eio, policy_path=p_eio)
    e1_bytes = (ws_eio / ".agents/rules/py_rule_clean.md").read_bytes()
    _write_authoring_fixture(ws_eio, body_text="# E2\n")
    renamed_count = 0
    orig_fsync = os.fsync
    tripped = False

    def _track_rename(rel: str) -> None:
        nonlocal renamed_count
        _ = rel
        renamed_count += 1

    def _fail_second_parent_fsync(fd: int) -> None:
        nonlocal tripped
        if renamed_count >= 1 and not tripped:
            tripped = True
            raise OSError(errno.EIO, "Simulated parent dir EIO")
        orig_fsync(fd)

    monkeypatch.setattr(os, "fsync", _fail_second_parent_fsync)
    with pytest.raises(DomainError) as eio_exc:
        _ = compile_workspace_rules(
            b_eio,
            ws_eio,
            policy_path=p_eio,
            fault_hooks=WalFaultHooks(after_destination_rename=_track_rename),
        )
    assert eio_exc.value.exit_code is ExitCode.IO_CONFIG
    assert (ws_eio / ".agents/rules/py_rule_clean.md").read_bytes() == e1_bytes
    assert not (ws_eio / STATE_DIR_NAME / JOURNAL_FILE_NAME).exists()
