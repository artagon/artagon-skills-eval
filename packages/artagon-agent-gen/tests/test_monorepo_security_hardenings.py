"""Dedicated security hardening regressions for Task 1.4 (A01-A06, SOL-9, A10, A13-A14)."""

from __future__ import annotations

import builtins
import contextlib
import json
import os
import resource
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import cast

import pytest

from artagon_agent_gen.cli import main as cli_main
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.hooks.events import CanonicalHookEvent, CoreHookEvent
from artagon_agent_gen.domain.hooks.models import HookBundle, HookRule
from artagon_agent_gen.domain.hooks.policy import PolicyHook
from artagon_agent_gen.domain.hooks.policy_routing import PolicyRouting
from artagon_agent_gen.domain.hooks.trust import mint_operator_trust_context
from artagon_agent_gen.domain.lint.models import LintPolicy
from artagon_agent_gen.domain.primitives import RawKebabSlug, RawSafeRelPath
from artagon_agent_gen.domain.result import Error, Ok
from artagon_agent_gen.ports.filesystem import ExistingFileSnapshot, WriteEntry
from artagon_agent_gen.shell._fs_locks import lock_base_dir, root_write_lock
from artagon_agent_gen.shell.fs import DirFdFilesystemAdapter
from artagon_agent_gen.shell.hooks import _binary_trust, _delegate, _trust_pins
from artagon_agent_gen.shell.hooks.compiler import compile_hook_bundle, write_hook_bundle
from artagon_agent_gen.shell.hooks.policy_ir import (
    MAX_POLICY_IR_BYTES,
    compile_policy_ir,
    render_policy_ir,
)
from artagon_agent_gen.shell.lint.provider_schemas import packaged_provider_schemas_dir
from artagon_agent_gen.shell.lint.runner import LintOptions, run_lint
from artagon_agent_gen.shell.loaders import dsl_worker
from artagon_agent_gen.shell.loaders.python_dsl import load_python_dsl_for_domain


def _make_private_root(tmp_path: Path, name: str) -> Path:
    """Create a 0o700 directory whose ancestors are non-writable by group/other."""
    root = tmp_path.resolve() / name
    root.mkdir(mode=0o700)
    root.chmod(0o700)
    return root


def _write_fake_bin(path: Path, body: str = "#!/bin/sh\necho ok\n") -> Path:
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)
    return path


# ---------------------------------------------------------------------------
# A01 & SOL-9: POSIX symlink(7)-accurate binary trust, shallow install, allowlisted env
# ---------------------------------------------------------------------------


def test_a01_sol9_posix_symlink_in_protected_dir_succeeds_while_writable_dir_rejected(
    tmp_path: Path,
) -> None:
    # Ensure tmp_path itself is 0o700 so ancestor checks reflect the test dir modes cleanly.
    tmp_path.chmod(0o700)
    real_dir = _make_private_root(tmp_path, "real_bin")
    link_dir = _make_private_root(tmp_path, "link_bin")
    real_bin = _write_fake_bin(real_dir / "agent-gen-hooks")

    # Ordinary POSIX/Linux symlink (always reports mode 0777 on Linux) inside 0o700 dir succeeds.
    symlink_bin = link_dir / "agent-gen-hooks"
    symlink_bin.symlink_to(real_bin)
    resolved = _binary_trust.validate_trusted_binary(symlink_bin)
    assert resolved == real_bin.resolve()

    # Resolution via PATH finds and validates the symlink cleanly.
    via_path = _delegate.resolve_hooks_binary(
        "hooks",
        env={},
        dev_release_dir=None,
        which=lambda name: str(symlink_bin) if name == "agent-gen-hooks" else None,
    )
    assert via_path == real_bin.resolve()

    # Explicit override via env accepts the trusted symlink cleanly.
    via_env = _delegate.resolve_hooks_binary(
        "hooks",
        env={"AGENT_GEN_HOOKS_BIN": str(symlink_bin)},
        dev_release_dir=None,
    )
    assert via_env == real_bin.resolve()

    # Broken symlink fails closed with ExitCode.IO_CONFIG.
    dangling = link_dir / "dangling-hooks"
    dangling.symlink_to(real_dir / "missing-binary")
    with pytest.raises(DomainError) as dangling_exc:
        _binary_trust.validate_trusted_binary(dangling)
    assert dangling_exc.value.exit_code is ExitCode.IO_CONFIG

    # Writable parent directory hijack fails closed even when target binary itself is 0o755.
    writable_dir = tmp_path / "writable_bin"
    writable_dir.mkdir()
    writable_dir.chmod(0o777)
    hijack_link = writable_dir / "agent-gen-hooks"
    hijack_link.symlink_to(real_bin)
    with pytest.raises(DomainError) as hijack_exc:
        _binary_trust.validate_trusted_binary(hijack_link)
    assert hijack_exc.value.exit_code is ExitCode.IO_CONFIG

    # Group/world-writable target binary fails closed.
    world_bin = _write_fake_bin(real_dir / "world-hooks")
    world_bin.chmod(0o777)
    with pytest.raises(DomainError) as mode_exc:
        _binary_trust.validate_trusted_binary(world_bin)
    assert mode_exc.value.exit_code is ExitCode.IO_CONFIG

    # Non-regular target (directory) fails closed.
    fake_dir_target = real_dir / "dir-as-bin"
    fake_dir_target.mkdir(mode=0o755)
    with pytest.raises(DomainError) as dir_exc:
        _binary_trust.validate_trusted_binary(fake_dir_target)
    assert dir_exc.value.exit_code is ExitCode.IO_CONFIG


def test_a01_shallow_install_and_missing_checkout_markers_disable_dev_release_dir(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # Shallow path (< 7 parents) must return None without IndexError.
    monkeypatch.setattr(_delegate, "__file__", "/opt/site/a.py")
    assert _delegate.default_dev_release_dir() is None

    # Deep path without monorepo checkout markers must return None (installed wheel safety).
    deep_file = tmp_path / "a" / "b" / "c" / "d" / "e" / "f" / "g" / "_delegate.py"
    deep_file.parent.mkdir(parents=True)
    deep_file.write_text("# stub\n", encoding="utf-8")
    monkeypatch.setattr(_delegate, "__file__", str(deep_file))
    assert _delegate.default_dev_release_dir() is None

    # Without dev_release_dir and without PATH match, resolve fails closed with ExitCode.IO_CONFIG.
    with pytest.raises(DomainError) as missing_exc:
        _delegate.resolve_hooks_binary(
            "hooks", env={}, dev_release_dir=None, which=lambda _name: None
        )
    assert missing_exc.value.exit_code is ExitCode.IO_CONFIG


def test_a01_delegate_env_allowlist_strips_metered_and_secret_vars_in_both_modes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tmp_path.chmod(0o700)
    bin_dir = _make_private_root(tmp_path, "env_probe_bin")
    probe = _write_fake_bin(
        bin_dir / "agent-gen-hooks",
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "print(json.dumps({'argv': sys.argv[1:], 'env': dict(os.environ)}))\n",
    )
    host_env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "XDG_CONFIG_HOME": str(tmp_path / "cfg"),
        "AGENT_GEN_HOOK_TOKEN": "allowed-hook-token-123",
        "ANTHROPIC_API_KEY": "sk-ant-forbidden",
        "OPENAI_API_KEY": "sk-openai-forbidden",
        "CODEX_API_KEY": "codex-forbidden",
        "GEMINI_API_KEY": "gemini-forbidden",
        "COPILOT_API_KEY": "copilot-forbidden",
        "COPILOT_PROVIDER_KEY": "copilot-prov-forbidden",
        "MY_CUSTOM_SECRET": "secret-forbidden",
    }

    # Subprocess mode: strips metered & secret keys and preserves argv containing '--' / '-x'.
    out_file = tmp_path / "out.json"
    probe_to_file = _write_fake_bin(
        bin_dir / "agent-gen-hooks-file",
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        f"open({str(out_file)!r}, 'w').write(json.dumps({{'argv': sys.argv[1:], 'env': dict(os.environ)}}))\n",
    )
    rc = _delegate.run_delegate(
        probe_to_file,
        ["status", "--", "--leading-dash"],
        use_exec=False,
        env=host_env,
    )
    assert rc == 0
    captured = json.loads(out_file.read_text(encoding="utf-8"))
    assert captured["argv"] == ["status", "--", "--leading-dash"]
    child_env = cast("dict[str, str]", captured["env"])
    assert child_env["AGENT_GEN_HOOK_TOKEN"] == "allowed-hook-token-123"
    for banned in (
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "CODEX_API_KEY",
        "GEMINI_API_KEY",
        "COPILOT_API_KEY",
        "COPILOT_PROVIDER_KEY",
        "MY_CUSTOM_SECRET",
    ):
        assert banned not in child_env

    # Execve mode: capture exact os.execve arguments.
    execve_calls: list[tuple[str, list[str], dict[str, str]]] = []
    monkeypatch.setattr(
        os,
        "execve",
        lambda path, argv, env: execve_calls.append((str(path), list(argv), dict(env))),
    )
    _ = _delegate.run_delegate(probe, ["verify", "--", "-v"], use_exec=True, env=host_env)
    assert len(execve_calls) == 1
    _, exec_argv, exec_env = execve_calls[0]
    assert exec_argv == [str(probe), "verify", "--", "-v"]
    assert exec_env["AGENT_GEN_HOOK_TOKEN"] == "allowed-hook-token-123"
    assert "ANTHROPIC_API_KEY" not in exec_env
    assert "OPENAI_API_KEY" not in exec_env
    assert "MY_CUSTOM_SECRET" not in exec_env


# ---------------------------------------------------------------------------
# A02: Trust-pin file parity (dirfd O_NOFOLLOW, worktree, mode, hardlink, FIFO, unknown keys)
# ---------------------------------------------------------------------------


def test_a02_trust_pin_loader_hardened_negative_matrix(tmp_path: Path) -> None:
    tmp_path.chmod(0o700)
    project_root = _make_private_root(tmp_path, "proj")
    user_dir = _make_private_root(tmp_path, "user_cfg")
    valid_toml = f'schema_version = "hook-trust/v1"\n[bundle_pins]\ndemo = "{"a" * 64}"\n'

    good = user_dir / "trust.toml"
    good.write_text(valid_toml, encoding="utf-8")
    good.chmod(0o600)
    pins = _trust_pins.load_hook_allowlist(good, project_roots=(project_root,))
    assert pins == {"demo": "a" * 64}

    # 1. Worktree / project-scope path rejected.
    in_project = project_root / "trust.toml"
    in_project.write_text(valid_toml, encoding="utf-8")
    in_project.chmod(0o600)
    with pytest.raises(DomainError) as proj_exc:
        _trust_pins.load_hook_allowlist(in_project, project_roots=(project_root,))
    assert proj_exc.value.exit_code is ExitCode.TRUST_DENIED

    # 2. Non-private mode (0o644) rejected.
    wide_file = user_dir / "wide.toml"
    wide_file.write_text(valid_toml, encoding="utf-8")
    wide_file.chmod(0o644)
    with pytest.raises(DomainError) as mode_exc:
        _trust_pins.load_hook_allowlist(wide_file, project_roots=(project_root,))
    assert mode_exc.value.exit_code is ExitCode.TRUST_DENIED

    # 3. Symlinked leaf and symlinked parent dir rejected.
    sym_leaf = user_dir / "sym.toml"
    sym_leaf.symlink_to(good)
    with pytest.raises(DomainError) as sym_exc:
        _trust_pins.load_hook_allowlist(sym_leaf, project_roots=(project_root,))
    assert sym_exc.value.exit_code is ExitCode.TRUST_DENIED

    sym_dir = tmp_path / "sym_cfg"
    sym_dir.symlink_to(user_dir)
    with pytest.raises(DomainError) as symdir_exc:
        _trust_pins.load_hook_allowlist(sym_dir / "trust.toml", project_roots=(project_root,))
    assert symdir_exc.value.exit_code is ExitCode.TRUST_DENIED

    # 4. Hardlinked trust file rejected (st_nlink > 1).
    hard_a = user_dir / "hard_a.toml"
    hard_a.write_text(valid_toml, encoding="utf-8")
    hard_a.chmod(0o600)
    hard_b = user_dir / "hard_b.toml"
    os.link(hard_a, hard_b)
    with pytest.raises(DomainError) as hard_exc:
        _trust_pins.load_hook_allowlist(hard_a, project_roots=(project_root,))
    assert hard_exc.value.exit_code is ExitCode.TRUST_DENIED

    # 5. FIFO rejected immediately without blocking (verified via timed subprocess).
    fifo = user_dir / "pipe.toml"
    os.mkfifo(fifo, 0o600)
    fifo_probe = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys\n"
                "from pathlib import Path\n"
                "from artagon_agent_gen.domain.errors import DomainError, ExitCode\n"
                "from artagon_agent_gen.shell.hooks import _trust_pins\n"
                "try:\n"
                "    _trust_pins.load_hook_allowlist(Path(sys.argv[1]), project_roots=(Path(sys.argv[2]),))\n"
                "    raise SystemExit(99)\n"
                "except DomainError as exc:\n"
                "    raise SystemExit(0 if exc.exit_code is ExitCode.TRUST_DENIED else 98)\n"
            ),
            str(fifo),
            str(project_root),
        ],
        timeout=3.0,
        capture_output=True,
        check=False,
    )
    assert fifo_probe.returncode == 0, fifo_probe.stderr

    # 6. Unknown top-level TOML key placed BEFORE [bundle_pins] with otherwise valid pins rejected.
    extra_key = user_dir / "extra.toml"
    extra_key.write_text(
        f'schema_version = "hook-trust/v1"\nunknown_top = "bad"\n[bundle_pins]\ndemo = "{"a" * 64}"\n',
        encoding="utf-8",
    )
    extra_key.chmod(0o600)
    with pytest.raises(DomainError) as key_exc:
        _trust_pins.load_hook_allowlist(extra_key, project_roots=(project_root,))
    assert key_exc.value.exit_code is ExitCode.VALIDATION


# ---------------------------------------------------------------------------
# A03: DSL worker fail-closed setrlimit, worker-only compile, bounded stderr, killpg
# ---------------------------------------------------------------------------


def test_a03_dsl_worker_setrlimit_fails_closed_before_execution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _boom(_res: int, _limits: tuple[int, int]) -> None:
        raise OSError("setrlimit denied")

    monkeypatch.setattr(resource, "setrlimit", _boom)
    with pytest.raises(OSError, match="setrlimit denied"):
        dsl_worker.apply_worker_resource_limits()


def test_a03_dsl_compile_runs_only_in_worker_and_bounds_stderr_and_kills_pgroup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proj = _make_private_root(tmp_path, "dsl_proj")

    # 1. Host must NOT call builtins.compile on DSL bytes; SyntaxError comes from worker.
    bad_syntax = proj / "bad_syntax.py"
    bad_syntax.write_text("def broken(:\n    pass\n", encoding="utf-8")
    bad_syntax.chmod(0o600)
    orig_compile = builtins.compile
    host_compiled_dsl: list[str] = []

    def _spy_compile(
        source: object, filename: object, mode: str, *args: object, **kwargs: object
    ) -> object:
        if "<dsl:" in str(filename):
            host_compiled_dsl.append(str(filename))
        return orig_compile(source, filename, mode, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(builtins, "compile", _spy_compile)
    syn_res = load_python_dsl_for_domain(
        bad_syntax,
        domain="agents",
        model_cls=HookBundle,
        project_root=proj,
        trust_python_dsl=True,
    )
    assert host_compiled_dsl == []
    assert isinstance(syn_res, Error)
    assert syn_res.error.reason_code is ReasonCode.SCHEMA_PARSE_ERROR

    # 2. Stderr flood exceeding WORKER_MAX_STDERR_BYTES fails closed with ExitCode.POLICY.
    stderr_flood = proj / "stderr_flood.py"
    stderr_flood.write_text(
        "import sys\n"
        "def build_bundle():\n"
        "    sys.stderr.write('X' * (128 * 1024))\n"
        "    sys.stderr.flush()\n"
        "    return {}\n",
        encoding="utf-8",
    )
    stderr_flood.chmod(0o600)
    flood_res = load_python_dsl_for_domain(
        stderr_flood,
        domain="agents",
        model_cls=HookBundle,
        project_root=proj,
        trust_python_dsl=True,
        timeout_sec=5.0,
    )
    assert isinstance(flood_res, Error)
    assert flood_res.error.exit_code is ExitCode.POLICY

    # 3. Timeout kills surviving forked descendant even when group leader exits immediately (QA-05 / F8 / D2-08 / D3-02 / D4-05).
    # Child holds an exclusive flock on `lock_file`, signals ready, then polls `os.getppid()` to
    # record `reparented_file` ONLY after the leader has actually exited and been reparented!
    lock_file = tmp_path / "timeout_child.lock"
    pid_file = tmp_path / "child.pid"
    reparented_file = tmp_path / "child.reparented"
    child_code = (
        "import fcntl, os, sys, time\n"
        "orig_ppid = os.getppid()\n"
        "fd = os.open(sys.argv[1], os.O_CREAT | os.O_RDWR, 0o600)\n"
        "fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
        "tmp = sys.argv[2] + '.tmp'\n"
        "with open(tmp, 'w', encoding='utf-8') as fh:\n"
        "    fh.write(str(os.getpid()))\n"
        "    fh.flush()\n"
        "os.replace(tmp, sys.argv[2])\n"
        "while os.getppid() == orig_ppid:\n"
        "    time.sleep(0.01)\n"
        "open(sys.argv[3], 'w', encoding='utf-8').write(f'{orig_ppid}->{os.getppid()}')\n"
        "time.sleep(60)\n"
    )
    pgroup_dsl = proj / "spawn_child.py"
    pgroup_dsl.write_text(
        "import os, subprocess, sys, time\n"
        "def build_bundle():\n"
        f"    subprocess.Popen([sys.executable, '-c', {child_code!r}, {str(lock_file)!r}, {str(pid_file)!r}, {str(reparented_file)!r}])\n"
        "    deadline = time.monotonic() + 2.0\n"
        f"    while not os.path.exists({str(pid_file)!r}) and time.monotonic() < deadline:\n"
        "        time.sleep(0.01)\n"
        f"    if not os.path.exists({str(pid_file)!r}):\n"
        "        raise RuntimeError('child failed to signal readiness')\n"
        "    os._exit(0)\n",
        encoding="utf-8",
    )
    pgroup_dsl.chmod(0o600)
    pg_res = load_python_dsl_for_domain(
        pgroup_dsl,
        domain="agents",
        model_cls=HookBundle,
        project_root=proj,
        trust_python_dsl=True,
        timeout_sec=3.0,
    )
    assert isinstance(pg_res, Error)
    assert pg_res.error.exit_code is ExitCode.POLICY
    assert "timeout" in str(pg_res.error).lower()
    assert pid_file.is_file(), "worker must have synchronized child readiness before exiting"
    assert reparented_file.is_file(), (
        "child must have observed leader exit/reparenting before timeout"
    )
    _wait_descendant_lock_released(
        lock_file,
        int(pid_file.read_text(encoding="utf-8").strip()),
        "Timeout forked DSL descendant",
    )


def _try_acquire_exclusive_lock(lock_file: Path) -> bool:
    import fcntl

    fd = os.open(lock_file, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        fcntl.flock(fd, fcntl.LOCK_UN)
        return True
    finally:
        os.close(fd)


def _wait_descendant_lock_released(lock_file: Path, pid: int, label: str) -> None:
    deadline = time.monotonic() + 3.0
    released = False
    try:
        while time.monotonic() < deadline:
            if _try_acquire_exclusive_lock(lock_file):
                released = True
                break
            time.sleep(0.02)
        assert released, f"{label} pid={pid} still held exclusive lock after process-group cleanup"
    finally:
        if not released:
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGKILL)


def test_a03_dsl_success_path_sweeps_detached_background_children(tmp_path: Path) -> None:
    """R2-3: Success-path background child with /dev/null stdio is swept before leader reap."""
    proj = tmp_path / "proj"
    proj.mkdir(mode=0o700)
    ok_lock_file = tmp_path / "ok_child.lock"
    ok_pid_file = tmp_path / "ok_child.pid"
    child_code = (
        "import fcntl, os, sys, time\n"
        "fd = os.open(sys.argv[1], os.O_CREAT | os.O_RDWR, 0o600)\n"
        "fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
        "tmp = sys.argv[2] + '.tmp'\n"
        "with open(tmp, 'w', encoding='utf-8') as fh:\n"
        "    fh.write(str(os.getpid()))\n"
        "    fh.flush()\n"
        "os.replace(tmp, sys.argv[2])\n"
        "time.sleep(60)\n"
    )
    ok_dsl = proj / "spawn_detached_ok.py"
    ok_dsl.write_text(
        "import os, subprocess, sys, time\n"
        "def build_bundle():\n"
        "    subprocess.Popen(\n"
        f"        [sys.executable, '-c', {child_code!r}, {str(ok_lock_file)!r}, {str(ok_pid_file)!r}],\n"
        "        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,\n"
        "    )\n"
        "    deadline = time.monotonic() + 5.0\n"
        f"    while not os.path.exists({str(ok_pid_file)!r}) and time.monotonic() < deadline:\n"
        "        time.sleep(0.02)\n"
        "    return {'name': 'ok-detached', 'rules': []}\n",
        encoding="utf-8",
    )
    ok_dsl.chmod(0o600)
    ok_res = load_python_dsl_for_domain(
        ok_dsl,
        domain="hooks",
        model_cls=HookBundle,
        project_root=proj,
        trust_python_dsl=True,
        timeout_sec=5.0,
    )
    assert not isinstance(ok_res, Error), f"Unexpected error: {ok_res}"
    assert ok_pid_file.is_file()
    _wait_descendant_lock_released(
        ok_lock_file,
        int(ok_pid_file.read_text(encoding="utf-8").strip()),
        "Success-path detached DSL descendant",
    )


def test_python_hook_path_globs_cwd_ancestors_and_compile_validation() -> None:
    """R2-1 & R2-2: Python match_hook_path and PolicyHook match Rust hook-policy semantics exactly."""
    from pydantic import ValidationError

    from artagon_agent_gen.domain.hooks.policy import PolicyHook
    from artagon_agent_gen.shims.glob import match_hook_path, needs_cwd_for_hook_path

    # Ancestor-aware cwd matching for subdirectory & guarded-dir sessions.
    assert match_hook_path("/p/secrets/k", "secrets/**", "/p") is True
    assert match_hook_path("/p/secrets/k", "secrets/**", "/p/sub") is True
    assert match_hook_path("/p/secrets/k", "secrets/**", "/p/secrets") is True
    assert match_hook_path("/other/place/secrets/k", "secrets/**", "/p/sub") is False
    # Relative payload paths joined to cwd match absolute and leading-** patterns.
    assert match_hook_path("secrets/k", "/p/secrets/**", "/p") is True
    assert match_hook_path("k", "**/secrets/**", "/p/secrets") is True
    assert match_hook_path("k", "secrets/**", "/p/secrets") is True
    # Missing cwd flags indeterminate relative-pattern/absolute-path AND any relative payload path (R3-3).
    assert needs_cwd_for_hook_path("/p/secrets/k", "secrets/**", None) is True
    assert needs_cwd_for_hook_path("/p/secrets/k", "**/.env*", None) is False
    assert needs_cwd_for_hook_path("secrets/k", "/p/secrets/**", None) is True
    assert needs_cwd_for_hook_path("k", "secrets/**", None) is True
    assert needs_cwd_for_hook_path("../secrets/k", "**/secrets/**", None) is True
    assert needs_cwd_for_hook_path("/p/secrets/k", "secrets/**", "/p/sub") is False
    # Unnormalized globs and Unicode control chars (C0, DEL, C1) rejected; printable non-ASCII allowed (D3-07).
    for bad in (
        "./secrets/**",
        "secrets//**",
        "secrets/",
        "../secrets/**",
        "secrets/\x07x",
        "secrets/\x7fx",
        "secrets/\u0085x",
        "secrets/\u009fx",
    ):
        assert match_hook_path("/p/secrets/k", bad, "/p") is False
        with pytest.raises(ValidationError):
            _ = PolicyHook(kind="policy", reason="block", path_globs=(bad,))
    ok_unicode = PolicyHook(kind="policy", reason="block", path_globs=("données/秘密/**",))
    assert ok_unicode.path_globs == ("données/秘密/**",)

    # R3-1 / R3-2: Compile warning emitted for relative non-`**/` path_globs, absent for `**/` or absolute patterns.
    from artagon_agent_gen.domain.harnesses.ids import HarnessId
    from artagon_agent_gen.domain.harnesses.registry import get_harness_profile
    from artagon_agent_gen.domain.hooks.events import CanonicalHookEvent
    from artagon_agent_gen.domain.hooks.models import HookRule
    from artagon_agent_gen.domain.hooks.policy_routing import PolicyRouting
    from artagon_agent_gen.domain.hooks.projector import project_hooks
    from artagon_agent_gen.domain.hooks.trust import mint_operator_trust_context
    from artagon_agent_gen.domain.primitives import RawKebabSlug

    profile = get_harness_profile(HarnessId.CLAUDE)
    trust = mint_operator_trust_context(trust_bundled_hooks=True)
    routing = PolicyRouting(
        mode="dispatch", dispatch_command="/usr/local/bin/agent-gen-hook-dispatch"
    )
    rel_rule = HookRule(
        event=CanonicalHookEvent(kind="canonical", event="pre_tool_use"),
        handler=PolicyHook(kind="policy", reason="block", path_globs=("secrets/**",)),
    )
    rel_proj = project_hooks(
        (rel_rule,),
        bundle_name=RawKebabSlug("warn-test"),
        bundle_sha256=None,
        profile=profile,
        scope="project",
        trust=trust,
        routing=routing,
    )
    assert any("Relative path_globs" in w and "cwd" in w for w in rel_proj.warnings)

    abs_rule = HookRule(
        event=CanonicalHookEvent(kind="canonical", event="pre_tool_use"),
        handler=PolicyHook(kind="policy", reason="block", path_globs=("**/.env*", "/p/secrets/**")),
    )
    abs_proj = project_hooks(
        (abs_rule,),
        bundle_name=RawKebabSlug("no-warn-test"),
        bundle_sha256=None,
        profile=profile,
        scope="project",
        trust=trust,
        routing=routing,
    )
    assert not any("Relative path_globs" in w for w in abs_proj.warnings)


# ---------------------------------------------------------------------------
# A04: Metadata-only drift diagnostics (zero printable preexisting byte leakage)
# ---------------------------------------------------------------------------


def test_a04_check_and_hooks_check_never_leak_preexisting_printable_canary(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    canary = "ORDINARY_PRINTABLE_CANARY_TOKEN_987654"
    spec = tmp_path / "agents.yaml"
    spec.write_text(
        "schema_version: agent-gen/v2\n"
        "name: drift-canary\n"
        "agents:\n"
        "  - slug: scout\n"
        "    description: Read-only scout.\n"
        "    policy: {kind: read_only}\n"
        "    capabilities: [{kind: file_read}]\n"
        "    targets: [claude]\n"
        "    body: {kind: markdown, markdown: '# scout\\n'}\n",
        encoding="utf-8",
    )
    out = tmp_path / "out"
    assert cli_main(["compile", str(spec), "-o", str(out)]) == int(ExitCode.OK)
    _ = capsys.readouterr()

    emitted = next(out.rglob("scout.md"))
    emitted.write_text(f"preexisting content: {canary}\n", encoding="utf-8")

    for fmt in ("json", "text"):
        rc = cli_main(["check", str(spec), "-o", str(out), "--format", fmt])
        cap = capsys.readouterr()
        assert rc == int(ExitCode.DRIFT)
        assert canary not in cap.out
        assert canary not in cap.err

    # Also verify hooks check metadata-only drift redaction.
    hook_spec = tmp_path / "hooks.json"
    hook_spec.write_text(
        json.dumps(
            {
                "name": "hook-canary",
                "rules": [
                    {
                        "event": {"kind": "canonical", "event": "pre_tool_use"},
                        "matcher": "Bash",
                        "handler": {"kind": "command", "command": "echo safe"},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    hook_out = tmp_path / "hook_out"
    assert cli_main(
        [
            "hooks",
            "compile",
            str(hook_spec),
            "-o",
            str(hook_out),
            "-t",
            "claude",
            "--allow-bundled-hooks",
        ]
    ) == int(ExitCode.OK)
    _ = capsys.readouterr()
    emitted_hook = next(hook_out.rglob("hooks.json"))
    emitted_hook.write_text(json.dumps({"preexisting": canary}) + "\n", encoding="utf-8")
    for fmt in ("json", "text"):
        rc = cli_main(
            [
                "hooks",
                "check",
                str(hook_spec),
                "-o",
                str(hook_out),
                "-t",
                "claude",
                "--allow-bundled-hooks",
                "--format",
                fmt,
            ]
        )
        cap = capsys.readouterr()
        assert rc == int(ExitCode.DRIFT)
        assert canary not in cap.out
        assert canary not in cap.err


# ---------------------------------------------------------------------------
# A05: Ancestor symlink substitution rejected for BOTH read and write roots
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("writable", [False, True], ids=["read-root", "write-root"])
def test_a05_ancestor_symlink_rejected_for_read_and_write_roots(
    tmp_path: Path,
    writable: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from artagon_agent_gen.shell import _fs_ops

    real_parent = tmp_path / "real_parent"
    real_child = real_parent / "child"
    real_child.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside_child = outside / "child"
    outside_child.mkdir(parents=True)
    outside_marker = outside_child / "sentinel.txt"
    outside_marker.write_text("untouched\n", encoding="utf-8")

    sym_parent = tmp_path / "sym_parent"
    sym_parent.symlink_to(real_parent)
    fs = DirFdFilesystemAdapter()
    with pytest.raises(DomainError) as exc:
        _ = fs.open_root(sym_parent / "child", writable=writable)
    assert exc.value.exit_code is ExitCode.PATH_SAFETY
    assert exc.value.reason_code is ReasonCode.SYMLINK_REJECTED

    # Synchronized swap between parent-dir resolution and child open must fail closed without touching outside.
    swap_parent = tmp_path / "swap_parent"
    swap_child = swap_parent / "child"
    swap_child.mkdir(parents=True)
    real_open = os.open
    swapped = False

    def _swap_before_child(path: object, flags: int, *args: object, **kwargs: object) -> int:
        nonlocal swapped
        if not swapped and str(path) == "child" and "dir_fd" in kwargs:
            swapped = True
            swap_child.rmdir()
            swap_child.symlink_to(outside_child)
        return real_open(path, flags, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(_fs_ops.os, "open", _swap_before_child)
    with pytest.raises(DomainError) as swap_exc:
        _ = fs.open_root(swap_child, writable=writable)
    assert swap_exc.value.exit_code is ExitCode.PATH_SAFETY
    assert swap_exc.value.reason_code is ReasonCode.SYMLINK_REJECTED
    assert outside_marker.read_text(encoding="utf-8") == "untouched\n"


# ---------------------------------------------------------------------------
# A06: No-clobber hook bundle writes under exclusive root lock
# ---------------------------------------------------------------------------


def test_a06_hook_bundle_write_locks_across_tmpdir_and_refuses_absent_clobber(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from artagon_agent_gen.shell import _fs_io

    # 1. Cooperating writers with different TMPDIR and XDG_RUNTIME_DIR share one lock identity.
    assert lock_base_dir({"TMPDIR": "/tmp/a", "XDG_RUNTIME_DIR": "/run/a"}) == lock_base_dir(
        {"TMPDIR": "/tmp/b", "XDG_RUNTIME_DIR": "/run/b"}
    )

    bundle = HookBundle(
        name=RawKebabSlug("noclobber-hooks"),
        rules=(
            HookRule(
                event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.PRE_TOOL_USE),
                matcher="Bash",
                handler=PolicyHook(kind="policy", reason="Block", tools=("Bash",)),
            ),
        ),
    )
    compiled = compile_hook_bundle(
        bundle,
        targets=("claude",),
        trust=mint_operator_trust_context(trust_bundled_hooks=True),
        routing=PolicyRouting(mode="dispatch"),
    )
    out = _make_private_root(tmp_path, "hook_noclobber")
    existing = out / "claude" / "hooks.json"
    existing.parent.mkdir(parents=True)
    existing.write_text('{"preexisting": true}\n', encoding="utf-8")

    fs = DirFdFilesystemAdapter()
    root = fs.open_root(out, writable=True)
    try:
        # 2. Absent-target CAS expectation refuses to clobber a preexisting file (no-clobber linkat).
        with pytest.raises(DomainError) as cas_exc:
            _ = fs.write_atomic_cas(
                root,
                WriteEntry(
                    rel_path=RawSafeRelPath("claude/hooks.json"),
                    payload=b'{"clobbered": true}\n',
                    expected_snapshot=ExistingFileSnapshot(
                        rel_path=RawSafeRelPath("claude/hooks.json"),
                        exists=False,
                    ),
                ),
            )
        assert cas_exc.value.exit_code is ExitCode.IO_CONFIG
        assert cas_exc.value.reason_code is ReasonCode.CAS_CONFLICT
        assert existing.read_text(encoding="utf-8") == '{"preexisting": true}\n'

        # 3. Overlapping write_hook_bundle while another writer holds root_write_lock fails closed.
        with root_write_lock(root.root_id):
            report = write_hook_bundle(compiled, root, fs)
            assert report.error is not None
            assert report.error.exit_code is ExitCode.IO_CONFIG
            assert report.error.reason_code is ReasonCode.CAS_CONFLICT
            assert report.written == ()
    finally:
        fs.close_root(root)

    # 4. QA-16: Real write_hook_bundle competing creator injected between absent snapshot and publish.
    race_out = _make_private_root(tmp_path, "hook_race")
    race_target = race_out / "claude" / "hooks.json"
    real_link = os.link
    injected = False

    def _inject_creator(src: str, dst: str, **kwargs: int | bool) -> None:
        nonlocal injected
        if not injected and dst == "hooks.json":
            injected = True
            race_target.parent.mkdir(parents=True, exist_ok=True)
            race_target.write_bytes(b'{"competing":"winner"}\n')
        real_link(src, dst, **kwargs)

    monkeypatch.setattr(_fs_io.os, "link", _inject_creator)
    race_root = fs.open_root(race_out, writable=True)
    try:
        race_report = write_hook_bundle(compiled, race_root, fs)
    finally:
        fs.close_root(race_root)
    assert injected is True
    assert race_report.error is not None
    assert race_report.error.reason_code is ReasonCode.CAS_CONFLICT
    assert race_report.failed_at == RawSafeRelPath("claude/hooks.json")
    assert race_target.read_bytes() == b'{"competing":"winner"}\n'
    assert list(race_out.rglob(".*.tmp")) == []


def test_council_r1_intermediate_symlink_hop_dispatch_trust_and_http_warning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify F5 (intermediate symlink hop), F2/QA-12 (no untrusted bare fallback), and F6 (onFailure warning)."""
    from artagon_agent_gen.cli.commands._hooks_support import build_policy_routing
    from artagon_agent_gen.shell.hooks._binary_trust import validate_trusted_binary

    # F5: Intermediate symlink sitting in a world-writable dir must be rejected even if outer & target are trusted.
    trusted_a = _make_private_root(tmp_path, "trusted_a")
    trusted_b = _make_private_root(tmp_path, "trusted_b")
    world_mid = tmp_path / "world_mid"
    world_mid.mkdir()
    world_mid.chmod(0o777)
    real_bin = trusted_b / "agent-gen-hook-dispatch"
    real_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    real_bin.chmod(0o755)
    mid_link = world_mid / "mid-link"
    mid_link.symlink_to(real_bin)
    outer_link = trusted_a / "agent-gen-hook-dispatch"
    outer_link.symlink_to(mid_link)
    with pytest.raises(DomainError) as hop_exc:
        _ = validate_trusted_binary(outer_link)
    assert hop_exc.value.exit_code is ExitCode.IO_CONFIG

    # F2 / QA-12: Untrusted PATH binary must raise DomainError (NEVER silently fall back to bare command).
    bad_dir = tmp_path / "writable_path"
    bad_dir.mkdir()
    bad_dir.chmod(0o777)
    bad_dispatch = bad_dir / "agent-gen-hook-dispatch"
    bad_dispatch.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    bad_dispatch.chmod(0o755)
    monkeypatch.delenv("AGENT_GEN_HOOK_DISPATCH_BIN", raising=False)
    monkeypatch.setenv("PATH", f"{bad_dir}:/usr/bin:/bin")
    monkeypatch.setattr(
        "artagon_agent_gen.cli.commands._hooks_support.default_dev_release_dir", lambda: None
    )
    with pytest.raises(DomainError) as path_exc:
        _ = build_policy_routing(
            fast_server=True, port=8735, allow_loopback_http=False, require_dispatch_binary=True
        )
    assert path_exc.value.exit_code is ExitCode.IO_CONFIG
    # Even portable validation (require_dispatch_binary=False) MUST reject an untrusted PATH candidate!
    with pytest.raises(DomainError) as val_exc:
        _ = build_policy_routing(
            fast_server=True, port=8735, allow_loopback_http=False, require_dispatch_binary=False
        )
    assert val_exc.value.exit_code is ExitCode.IO_CONFIG

    # Missing implicit binary (no overrides, empty PATH) fails closed on compile (require_dispatch_binary=True).
    monkeypatch.setenv("PATH", str(_make_private_root(tmp_path, "empty_path")))
    with pytest.raises(DomainError) as miss_exc:
        _ = build_policy_routing(
            fast_server=True, port=8735, allow_loopback_http=False, require_dispatch_binary=True
        )
    assert miss_exc.value.exit_code is ExitCode.IO_CONFIG

    # F6: HTTP fail-closed rule emits minimum Claude Code version warning naming >= 2.1.295 & --fast-server.
    bundle = HookBundle(
        name=RawKebabSlug("http-warn-hooks"),
        rules=(
            HookRule(
                event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.PRE_TOOL_USE),
                matcher="Bash",
                fail_closed=True,
                handler=PolicyHook(kind="policy", reason="Block", tools=("Bash",)),
            ),
        ),
    )
    from artagon_agent_gen.domain.harnesses import HarnessId

    http_compiled = compile_hook_bundle(
        bundle,
        targets=(HarnessId.CLAUDE,),
        trust=mint_operator_trust_context(trust_bundled_hooks=True),
        routing=PolicyRouting(mode="http"),
    )
    assert any("2.1.295" in w and "--fast-server" in w for w in http_compiled.warnings), (
        http_compiled.warnings
    )


# ---------------------------------------------------------------------------
# A10: hook-policy/v1 MAX_POLICY_IR_BYTES (1 << 20) exact limit and +1 byte
# ---------------------------------------------------------------------------


def test_a10_policy_ir_enforces_exact_max_bytes_limit_before_write() -> None:
    assert MAX_POLICY_IR_BYTES == 1 << 20
    # Compute exact padding so rendered JSON + trailing "\n" equals MAX_POLICY_IR_BYTES.
    base_bytes = render_policy_ir({"pad": ""})
    exact_pad = MAX_POLICY_IR_BYTES - len(base_bytes)
    exact_bytes = render_policy_ir({"pad": "a" * exact_pad})
    assert len(exact_bytes) == MAX_POLICY_IR_BYTES

    # +1 byte fails closed with ExitCode.VALIDATION / ReasonCode.VALIDATION_FAILED.
    with pytest.raises(DomainError) as exc:
        _ = render_policy_ir({"pad": "a" * (exact_pad + 1)})
    assert exc.value.exit_code is ExitCode.VALIDATION
    assert exc.value.reason_code is ReasonCode.VALIDATION_FAILED

    # End-to-end compile_policy_ir rejects an oversized multi-rule HookBundle before writing.
    patterns = tuple(f"pattern_{i:02d}_" + ("x" * 200) for i in range(64))
    many_rules = tuple(
        HookRule(
            id=f"rule-{idx:03d}",
            event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.PRE_TOOL_USE),
            matcher="Bash",
            handler=PolicyHook(
                kind="policy",
                reason="Oversized IR test",
                tools=("Bash",),
                command_regex=patterns,
            ),
        )
        for idx in range(90)
    )
    huge_bundle = HookBundle(name=RawKebabSlug("huge-policy"), rules=many_rules)
    with pytest.raises(DomainError) as bundle_exc:
        _ = compile_policy_ir(huge_bundle)
    assert bundle_exc.value.exit_code is ExitCode.VALIDATION
    assert bundle_exc.value.reason_code is ReasonCode.VALIDATION_FAILED


# ---------------------------------------------------------------------------
# A13: Non-filterable --provider-schemas prerequisite across text/JSON/SARIF
# ---------------------------------------------------------------------------


def _copy_writable_tree(src: Path, dst: Path) -> None:
    shutil.copytree(src, dst)
    for root_dir, dirs, files in os.walk(dst):
        os.chmod(root_dir, 0o700)
        for d in dirs:
            os.chmod(os.path.join(root_dir, d), 0o700)
        for f in files:
            os.chmod(os.path.join(root_dir, f), 0o600)


def test_a13_provider_schemas_integrity_cannot_be_filtered_out(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tampered_dir = tmp_path / "bad_schemas"
    _copy_writable_tree(packaged_provider_schemas_dir(), tampered_dir)
    first_schema = next(p for p in sorted(tampered_dir.rglob("*.schema.json")))
    first_schema.write_text(first_schema.read_text(encoding="utf-8") + "\n ", encoding="utf-8")

    # Even with ignore/allow/select filters, run_lint fails closed with Error.
    res = run_lint(
        (),
        options=LintOptions(
            provider_schemas=True,
            schemas_dir=tampered_dir,
            policy=LintPolicy(
                ignore=frozenset({"AG-SCHEMA-002"}),
                allow=frozenset({"AG-SCHEMA-002"}),
                select=frozenset({"AG-FMT-001"}),
            ),
        ),
    )
    assert isinstance(res, Error)
    assert res.error.exit_code is ExitCode.VALIDATION

    # Symlinked schema member fails closed with PATH_SAFETY.
    sym_dir = tmp_path / "sym_schemas"
    _copy_writable_tree(packaged_provider_schemas_dir(), sym_dir)
    target = next(p for p in sorted(sym_dir.rglob("*.schema.json")))
    backup = tmp_path / "outside.schema.json"
    shutil.copyfile(target, backup)
    target.unlink()
    target.symlink_to(backup)
    sym_res = run_lint((), options=LintOptions(provider_schemas=True, schemas_dir=sym_dir))
    assert isinstance(sym_res, Error)
    assert sym_res.error.exit_code is ExitCode.PATH_SAFETY

    # CLI across text, json, and sarif fails closed even with --ignore AG-SCHEMA-002.
    monkeypatch.setattr(
        "artagon_agent_gen.shell.lint.provider_schemas.packaged_provider_schemas_dir",
        lambda: tampered_dir,
    )
    for fmt in ("text", "json", "sarif"):
        rc = cli_main(
            [
                "lint",
                "--provider-schemas",
                "--ignore",
                "AG-SCHEMA-002",
                "--format",
                fmt,
            ]
        )
        cap = capsys.readouterr()
        assert rc == int(ExitCode.VALIDATION)
        if fmt in ("json", "sarif"):
            data = json.loads(cap.out)
            assert data["ok"] is False
        else:
            assert "FAILED" in cap.err


# ---------------------------------------------------------------------------
# A14: walk_report explicit skip diagnostics & exact examined decoded text count
# ---------------------------------------------------------------------------


def test_a14_mixed_hardlink_invalid_utf8_and_binary_tree_reports_explicit_skips(
    tmp_path: Path,
) -> None:
    tree = _make_private_root(tmp_path, "mixed_lint_tree")
    (tree / "good.md").write_text("# Clean Doc\n\nAll valid UTF-8.\n", encoding="utf-8")
    (tree / "bad_utf8.md").write_bytes(b"# Broken\xff\xfe\n")
    (tree / "image.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\xff")
    hard_src = tmp_path / "outside_hardlink_src.md"
    hard_src.write_text("# Outside\n", encoding="utf-8")
    os.link(hard_src, tree / "hardlinked.md")

    res = run_lint((tree,))
    assert isinstance(res, Ok)
    report = res.ok
    # ONLY good.md was examined as decoded text (bad_utf8.md, hardlinked.md, image.png excluded).
    assert report.files_scanned == 1
    by_rule = {f.rule_id: f for f in report.findings}
    assert "AG-FS-001" in by_rule
    assert by_rule["AG-FS-001"].path == "hardlinked.md"
    assert "AG-FS-002" in by_rule
    assert by_rule["AG-FS-002"].path == "bad_utf8.md"

    # Hardlinked required SKILL.md fails closed with PATH_SAFETY / HARDLINK_REJECTED.
    skill_dir = _make_private_root(tmp_path, "hardlinked_skill")
    skill_src = tmp_path / "src_skill.md"
    skill_src.write_text("---\nname: demo\ndescription: Demo.\n---\n# Demo\n", encoding="utf-8")
    os.link(skill_src, skill_dir / "SKILL.md")
    skill_res = run_lint((skill_dir,))
    assert isinstance(skill_res, Error)
    assert skill_res.error.exit_code is ExitCode.PATH_SAFETY
    assert skill_res.error.reason_code is ReasonCode.HARDLINK_REJECTED
