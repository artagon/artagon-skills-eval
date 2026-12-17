"""Real-disk dir_fd confinement, CAS, mode clamping, APFS collision, and shell adapter tests."""

from __future__ import annotations

import errno
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.primitives import RawEnvVarName, RawSafeRelPath
from artagon_agent_gen.ports.filesystem import ExistingFileSnapshot, WriteEntry
from artagon_agent_gen.shell import _fs_io, _fs_ops
from artagon_agent_gen.shell.bootstrap import (
    SecretUnsealCapability,
    build_app_context,
    open_confined_root,
)
from artagon_agent_gen.shell.env import OsEnvAdapter, detect_os_platform
from artagon_agent_gen.shell.fs import (
    DirFdConfinedRoot,
    DirFdFilesystemAdapter,
    assert_no_path_collisions,
)
from artagon_agent_gen.shell.git import SubprocessGitAdapter, build_sanitized_git_env


@pytest.mark.parametrize(
    "bad_rel",
    [
        pytest.param("", id="empty"),
        pytest.param("../escape.md", id="parent-traversal"),
        pytest.param("a/../b.md", id="nested-traversal"),
        pytest.param("./a.md", id="leading-dot"),
        pytest.param("a/./b.md", id="inner-dot"),
        pytest.param("/etc/passwd", id="leading-slash"),
        pytest.param("~/secret", id="leading-tilde"),
        pytest.param("a\\b.md", id="backslash"),
        pytest.param("file:///etc/passwd", id="file-uri"),
        pytest.param("https://example.com/a", id="https-uri"),
        pytest.param("C:/windows/system.ini", id="windows-drive"),
        pytest.param("bad\x00name.md", id="nul-byte"),
        pytest.param("bad\nname.md", id="newline-control"),
    ],
)
def test_invalid_relative_paths_rejected_fail_closed(tmp_path: Path, bad_rel: str) -> None:
    fs = DirFdFilesystemAdapter()
    with fs.open_root(tmp_path, writable=True) as root:
        with pytest.raises(DomainError) as read_exc:
            fs.read_regular_snapshot(root, RawSafeRelPath(bad_rel))
        assert read_exc.value.exit_code is ExitCode.PATH_SAFETY
        assert read_exc.value.reason_code is ReasonCode.PATH_SAFETY_VIOLATION

        with pytest.raises(DomainError) as write_exc:
            fs.write_atomic_cas(
                root,
                WriteEntry(rel_path=RawSafeRelPath(bad_rel), payload=b"x"),
            )
        assert write_exc.value.exit_code is ExitCode.PATH_SAFETY
        assert write_exc.value.reason_code is ReasonCode.PATH_SAFETY_VIOLATION


def test_open_root_rejects_nul_non_dir_and_symlinks(tmp_path: Path) -> None:
    fs = DirFdFilesystemAdapter()

    with pytest.raises(DomainError) as nul_exc:
        fs.open_root(Path(f"{tmp_path}/bad\x00root"))
    assert nul_exc.value.exit_code is ExitCode.PATH_SAFETY

    regular_file = tmp_path / "not_a_dir.txt"
    regular_file.write_text("hi\n", encoding="utf-8")
    with pytest.raises(DomainError) as file_exc:
        fs.open_root(regular_file)
    assert file_exc.value.exit_code is ExitCode.PATH_SAFETY

    real_target = tmp_path / "real_target"
    real_target.mkdir()
    (real_target / "nested").mkdir()
    sym_root = tmp_path / "sym_root"
    sym_root.symlink_to(real_target)

    with pytest.raises(DomainError) as sym_root_exc:
        fs.open_root(sym_root)
    assert sym_root_exc.value.exit_code is ExitCode.PATH_SAFETY
    assert sym_root_exc.value.reason_code is ReasonCode.SYMLINK_REJECTED

    with pytest.raises(DomainError) as sym_ancestor_exc:
        fs.open_root(sym_root / "nested")
    assert sym_ancestor_exc.value.exit_code is ExitCode.PATH_SAFETY
    assert sym_ancestor_exc.value.reason_code is ReasonCode.SYMLINK_REJECTED


def test_symlink_intermediate_and_leaf_refused_across_ops(tmp_path: Path) -> None:
    root_dir = tmp_path / "workspace"
    outside_dir = tmp_path / "outside"
    root_dir.mkdir()
    outside_dir.mkdir()
    outside_file = outside_dir / "secret.txt"
    outside_file.write_bytes(b"SECRET_DATA")

    (root_dir / "linked_dir").symlink_to(outside_dir)
    (root_dir / "linked_leaf.txt").symlink_to(outside_file)
    (root_dir / "dangling.txt").symlink_to(outside_dir / "missing.txt")

    fs = DirFdFilesystemAdapter()
    with fs.open_root(root_dir, writable=True) as root:
        for rel in ("linked_dir/secret.txt", "linked_leaf.txt", "dangling.txt"):
            with pytest.raises(DomainError) as read_exc:
                fs.read_regular_snapshot(root, RawSafeRelPath(rel))
            assert read_exc.value.exit_code is ExitCode.PATH_SAFETY
            assert read_exc.value.reason_code is ReasonCode.SYMLINK_REJECTED

            with pytest.raises(DomainError) as write_exc:
                fs.write_atomic_cas(root, WriteEntry(rel_path=RawSafeRelPath(rel), payload=b"new"))
            assert write_exc.value.exit_code is ExitCode.PATH_SAFETY
            assert write_exc.value.reason_code is ReasonCode.SYMLINK_REJECTED

        with pytest.raises(DomainError) as list_exc:
            fs.list_regular_files(root)
        assert list_exc.value.exit_code is ExitCode.PATH_SAFETY
        assert list_exc.value.reason_code is ReasonCode.SYMLINK_REJECTED

    assert outside_file.read_bytes() == b"SECRET_DATA"


def test_darwin_system_root_prefix_allowed_but_tree_symlinks_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fs = DirFdFilesystemAdapter()
    resolved = tmp_path.resolve()
    if sys.platform == "darwin" and str(resolved).startswith("/private/var/"):
        var_alias = Path("/var") / resolved.relative_to("/private/var")
        assert Path("/var").is_symlink()
        with (
            fs.open_root(var_alias, writable=True) as alias_root,
            fs.open_root(resolved, writable=False) as canon_root,
        ):
            assert alias_root.root_id.dev == canon_root.root_id.dev
            assert alias_root.root_id.ino == canon_root.root_id.ino
            assert alias_root.root_id.canonical_root == str(resolved)
            snap = fs.write_atomic_cas(
                alias_root,
                WriteEntry(rel_path=RawSafeRelPath("ok.txt"), payload=b"hello\n"),
            )
            assert snap.exists is True
            assert snap.content == b"hello\n"
            # Symlink inside tree named "var" must STILL be rejected!
            (resolved / "var").symlink_to("/private/var")
            with pytest.raises(DomainError) as inner_exc:
                fs.read_regular_snapshot(alias_root, RawSafeRelPath("var/anything"))
            assert inner_exc.value.exit_code is ExitCode.PATH_SAFETY
            assert inner_exc.value.reason_code is ReasonCode.SYMLINK_REJECTED

    # Platform-independent unit coverage for Darwin system-root link guard
    monkeypatch.setattr(_fs_ops.platform, "system", lambda: "Linux")
    assert _fs_ops._is_allowed_darwin_system_link(Path("/var"), 1) is False
    monkeypatch.setattr(_fs_ops.platform, "system", lambda: "Darwin")
    assert _fs_ops._is_allowed_darwin_system_link(Path("/nested/var"), 2) is False
    monkeypatch.setattr(_fs_ops.os.path, "realpath", lambda _p: "/private/var")
    assert _fs_ops._is_allowed_darwin_system_link(Path("/var"), 1) is True
    monkeypatch.setattr(_fs_ops.os.path, "realpath", lambda _p: "/evil/var")
    assert _fs_ops._is_allowed_darwin_system_link(Path("/var"), 1) is False


def test_fifo_non_blocking_refusal_does_not_hang(tmp_path: Path) -> None:
    fifo_path = tmp_path / "named.fifo"
    os.mkfifo(fifo_path)

    fs = DirFdFilesystemAdapter()
    with fs.open_root(tmp_path, writable=True) as root:
        with pytest.raises(DomainError) as read_exc:
            fs.read_regular_snapshot(root, RawSafeRelPath("named.fifo"))
        assert read_exc.value.exit_code is ExitCode.PATH_SAFETY
        assert read_exc.value.reason_code is ReasonCode.SPECIAL_FILE_REJECTED

        with pytest.raises(DomainError) as write_exc:
            fs.write_atomic_cas(
                root,
                WriteEntry(rel_path=RawSafeRelPath("named.fifo"), payload=b"x"),
            )
        assert write_exc.value.exit_code is ExitCode.PATH_SAFETY
        assert write_exc.value.reason_code is ReasonCode.SPECIAL_FILE_REJECTED


def test_hardlink_read_and_replace_refused(tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"ORIGINAL_OUTSIDE")
    root_dir = tmp_path / "confined"
    root_dir.mkdir()
    os.link(outside, root_dir / "hardlinked.txt")

    fs = DirFdFilesystemAdapter()
    with fs.open_root(root_dir, writable=True) as root:
        with pytest.raises(DomainError) as read_exc:
            fs.read_regular_snapshot(root, RawSafeRelPath("hardlinked.txt"))
        assert read_exc.value.exit_code is ExitCode.PATH_SAFETY
        assert read_exc.value.reason_code is ReasonCode.HARDLINK_REJECTED

        with pytest.raises(DomainError) as write_exc:
            fs.write_atomic_cas(
                root,
                WriteEntry(rel_path=RawSafeRelPath("hardlinked.txt"), payload=b"OVERWRITE"),
            )
        assert write_exc.value.exit_code is ExitCode.PATH_SAFETY
        assert write_exc.value.reason_code is ReasonCode.HARDLINK_REJECTED

        # list_regular_files excludes multi-link hardlinks
        assert fs.list_regular_files(root) == ()

    assert outside.read_bytes() == b"ORIGINAL_OUTSIDE"


def test_directory_leaf_and_enotdir_eloop_exdev_errno_mappings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "dir_leaf").mkdir()
    (tmp_path / "file_blocker").write_bytes(b"not a dir")

    fs = DirFdFilesystemAdapter()
    with fs.open_root(tmp_path, writable=True) as root:
        with pytest.raises(DomainError) as dir_read_exc:
            fs.read_regular_snapshot(root, RawSafeRelPath("dir_leaf"))
        assert dir_read_exc.value.exit_code is ExitCode.PATH_SAFETY
        assert dir_read_exc.value.reason_code is ReasonCode.SPECIAL_FILE_REJECTED

        with pytest.raises(DomainError) as dir_write_exc:
            fs.write_atomic_cas(
                root,
                WriteEntry(rel_path=RawSafeRelPath("dir_leaf"), payload=b"x"),
            )
        assert dir_write_exc.value.exit_code is ExitCode.PATH_SAFETY
        assert dir_write_exc.value.reason_code is ReasonCode.SPECIAL_FILE_REJECTED

        with pytest.raises(DomainError) as enotdir_exc:
            fs.read_regular_snapshot(root, RawSafeRelPath("file_blocker/child.txt"))
        assert enotdir_exc.value.exit_code is ExitCode.PATH_SAFETY
        assert enotdir_exc.value.reason_code is ReasonCode.PATH_SAFETY_VIOLATION

        # Race-window os.replace errors on existing-file overwrite map to PATH_SAFETY with cleanup
        (tmp_path / "target.txt").write_bytes(b"preexisting")
        for err_no, expected_reason in (
            (errno.EISDIR, ReasonCode.SPECIAL_FILE_REJECTED),
            (errno.ENOTDIR, ReasonCode.PATH_SAFETY_VIOLATION),
            (errno.ELOOP, ReasonCode.SYMLINK_REJECTED),
            (errno.EXDEV, ReasonCode.PATH_SAFETY_VIOLATION),
        ):

            def _fail_replace(
                *_args: object,
                _err: int = err_no,
                **_kwargs: object,
            ) -> None:
                raise OSError(_err, os.strerror(_err))

            monkeypatch.setattr(_fs_io.os, "replace", _fail_replace)
            with pytest.raises(DomainError) as rep_exc:
                fs.write_atomic_cas(
                    root,
                    WriteEntry(rel_path=RawSafeRelPath("target.txt"), payload=b"payload"),
                )
            assert rep_exc.value.exit_code is ExitCode.PATH_SAFETY
            assert rep_exc.value.reason_code is expected_reason
            assert list(tmp_path.glob("*.tmp")) == []

    # Generic I/O errno maps to IO_CONFIG
    generic_err = _fs_ops.map_os_error(OSError(errno.ENOSPC, "no space"), "target.txt")
    assert generic_err.exit_code is ExitCode.IO_CONFIG
    assert generic_err.reason_code is ReasonCode.IO_CONFIG_ERROR


def test_mount_swap_st_dev_mismatch_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "a.txt").write_bytes(b"ok")

    fs = DirFdFilesystemAdapter()
    real_fstat = os.fstat
    with fs.open_root(tmp_path, writable=False) as root:
        root_fd = root.require_fd()

        def _fake_mount_swap_fstat(fd: int) -> os.stat_result:
            real_st = real_fstat(fd)
            if fd == root_fd:
                return real_st
            return os.stat_result(
                (
                    real_st.st_mode,
                    real_st.st_ino,
                    real_st.st_dev + 999,
                    real_st.st_nlink,
                    real_st.st_uid,
                    real_st.st_gid,
                    real_st.st_size,
                    real_st.st_atime,
                    real_st.st_mtime,
                    real_st.st_ctime,
                )
            )

        monkeypatch.setattr(_fs_ops.os, "fstat", _fake_mount_swap_fstat)
        with pytest.raises(DomainError) as exc:
            fs.read_regular_snapshot(root, RawSafeRelPath("sub/a.txt"))
        assert exc.value.exit_code is ExitCode.PATH_SAFETY
        assert exc.value.reason_code is ReasonCode.PATH_SAFETY_VIOLATION


def test_short_write_zero_bytes_and_base_exception_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    existing = tmp_path / "config.json"
    existing.write_bytes(b'{"stable": true}\n')

    fs = DirFdFilesystemAdapter()
    with fs.open_root(tmp_path, writable=True) as root:
        # Short write returning 0 bytes fails closed and leaves existing file & dir clean
        monkeypatch.setattr(_fs_io.os, "write", lambda _fd, _buf: 0)
        with pytest.raises(DomainError) as short_exc:
            fs.write_atomic_cas(
                root,
                WriteEntry(rel_path=RawSafeRelPath("config.json"), payload=b"new data"),
            )
        assert short_exc.value.exit_code is ExitCode.IO_CONFIG
        assert existing.read_bytes() == b'{"stable": true}\n'
        assert list(tmp_path.glob(".*.tmp")) == []

        # BaseException (KeyboardInterrupt) cleans up temp file and bare-raises unmodified
        def _interrupt_write(_fd: int, _buf: object) -> int:
            raise KeyboardInterrupt("simulated-sigint")

        monkeypatch.setattr(_fs_io.os, "write", _interrupt_write)
        with pytest.raises(KeyboardInterrupt, match="simulated-sigint"):
            fs.write_atomic_cas(
                root,
                WriteEntry(rel_path=RawSafeRelPath("config.json"), payload=b"new data"),
            )
        assert existing.read_bytes() == b'{"stable": true}\n'
        assert list(tmp_path.glob(".*.tmp")) == []


def test_cas_concurrent_modification_creation_and_deletion(tmp_path: Path) -> None:
    fs = DirFdFilesystemAdapter()
    rel = RawSafeRelPath("nested/state.json")

    with fs.open_root(tmp_path, writable=True) as root:
        missing_snap = fs.read_regular_snapshot(root, rel)
        assert missing_snap.exists is False

        # Initial CAS create with missing snapshot succeeds
        snap_v1 = fs.write_atomic_cas(
            root,
            WriteEntry(rel_path=rel, payload=b'{"v": 1}\n', expected_snapshot=missing_snap),
        )
        assert snap_v1.exists is True
        assert snap_v1.content == b'{"v": 1}\n'

        # Re-using missing snapshot fails with CAS_CONFLICT (concurrent creation)
        with pytest.raises(DomainError) as create_conflict:
            fs.write_atomic_cas(
                root,
                WriteEntry(rel_path=rel, payload=b'{"v": 2}\n', expected_snapshot=missing_snap),
            )
        assert create_conflict.value.exit_code is ExitCode.IO_CONFIG
        assert create_conflict.value.reason_code is ReasonCode.CAS_CONFLICT

        # Concurrent modification via external write invalidates snap_v1
        target_path = tmp_path / "nested" / "state.json"
        target_path.write_bytes(b'{"v": 99}\n')
        with pytest.raises(DomainError) as mod_conflict:
            fs.write_atomic_cas(
                root,
                WriteEntry(rel_path=rel, payload=b'{"v": 2}\n', expected_snapshot=snap_v1),
            )
        assert mod_conflict.value.exit_code is ExitCode.IO_CONFIG
        assert mod_conflict.value.reason_code is ReasonCode.CAS_CONFLICT
        assert target_path.read_bytes() == b'{"v": 99}\n'

        # Fresh snapshot succeeds
        snap_v99 = fs.read_regular_snapshot(root, rel)
        snap_v2 = fs.write_atomic_cas(
            root,
            WriteEntry(rel_path=rel, payload=b'{"v": 2}\n', expected_snapshot=snap_v99),
        )
        assert snap_v2.content == b'{"v": 2}\n'

        # Concurrent deletion invalidates snap_v2
        target_path.unlink()
        with pytest.raises(DomainError) as del_conflict:
            fs.write_atomic_cas(
                root,
                WriteEntry(rel_path=rel, payload=b'{"v": 3}\n', expected_snapshot=snap_v2),
            )
        assert del_conflict.value.exit_code is ExitCode.IO_CONFIG
        assert del_conflict.value.reason_code is ReasonCode.CAS_CONFLICT


def test_mode_preservation_and_0600_clamping(tmp_path: Path) -> None:
    fs = DirFdFilesystemAdapter()
    with fs.open_root(tmp_path, writable=True) as root:
        # New secret file clamped to 0o600 even if entry.mode is 0o644
        s1 = fs.write_atomic_cas(
            root,
            WriteEntry(rel_path=RawSafeRelPath("secrets/mcp.json"), payload=b"{}\n", mode=0o644),
            max_mode=0o600,
        )
        assert s1.mode == 0o600
        assert stat.S_IMODE((tmp_path / "secrets/mcp.json").stat().st_mode) == 0o600
        assert stat.S_IMODE((tmp_path / "secrets").stat().st_mode) == 0o700

        # Existing 0o644 file clamped down to 0o600 on secret surface
        open_file = tmp_path / "existing.json"
        open_file.write_bytes(b"old\n")
        os.chmod(open_file, 0o644)
        s2 = fs.write_atomic_cas(
            root,
            WriteEntry(rel_path=RawSafeRelPath("existing.json"), payload=b"new\n", mode=0o644),
            max_mode=0o600,
        )
        assert s2.mode == 0o600
        assert stat.S_IMODE(open_file.stat().st_mode) == 0o600

        # Existing 0o600 file preserved (not widened to 0o644) when max_mode is None
        s3 = fs.write_atomic_cas(
            root,
            WriteEntry(rel_path=RawSafeRelPath("existing.json"), payload=b"newer\n", mode=0o644),
        )
        assert s3.mode == 0o600

        # Narrower existing 0o400 mode preserved under 0o600 cap
        os.chmod(open_file, 0o400)
        s4 = fs.write_atomic_cas(
            root,
            WriteEntry(rel_path=RawSafeRelPath("existing.json"), payload=b"strict\n", mode=0o644),
            max_mode=0o600,
        )
        assert s4.mode == 0o400

        # Explicit preserve_existing_mode=False sets requested mode
        s5 = fs.write_atomic_cas(
            root,
            WriteEntry(rel_path=RawSafeRelPath("existing.json"), payload=b"forced\n", mode=0o644),
            preserve_existing_mode=False,
        )
        assert s5.mode == 0o644


def test_read_only_and_closed_root_fail_closed(tmp_path: Path) -> None:
    fs = DirFdFilesystemAdapter()
    ro_root = fs.open_root(tmp_path, writable=False)
    try:
        with pytest.raises(DomainError) as ro_exc:
            fs.write_atomic_cas(
                ro_root,
                WriteEntry(rel_path=RawSafeRelPath("a.txt"), payload=b"x"),
            )
        assert ro_exc.value.exit_code is ExitCode.IO_CONFIG
    finally:
        fs.close_root(ro_root)

    assert ro_root.is_closed is True
    with pytest.raises(DomainError) as closed_exc:
        fs.read_regular_snapshot(ro_root, RawSafeRelPath("a.txt"))
    assert closed_exc.value.exit_code is ExitCode.IO_CONFIG


def test_apfs_casefold_nfc_and_aliased_root_collision_detection(tmp_path: Path) -> None:
    dir_a = tmp_path / "root_a"
    dir_b = tmp_path / "root_b"
    dir_a.mkdir()
    dir_b.mkdir()

    fs = DirFdFilesystemAdapter()
    with (
        fs.open_root(dir_a) as root_a1,
        fs.open_root(dir_a) as root_a2,
        fs.open_root(dir_b) as root_b,
    ):
        # Case-only collision under same root
        with pytest.raises(DomainError) as case_exc:
            assert_no_path_collisions(
                [
                    (root_a1.root_id, RawSafeRelPath("agents/Alpha.md")),
                    (root_a1.root_id, RawSafeRelPath("agents/alpha.md")),
                ]
            )
        assert case_exc.value.exit_code is ExitCode.PATH_SAFETY
        assert case_exc.value.reason_code is ReasonCode.PATH_COLLISION

        # NFC vs NFD Unicode collision under same root
        with pytest.raises(DomainError) as nfc_exc:
            assert_no_path_collisions(
                [
                    (root_a1.root_id, RawSafeRelPath("agents/caf\u00e9.md")),
                    (root_a1.root_id, RawSafeRelPath("agents/cafe\u0301.md")),
                ]
            )
        assert nfc_exc.value.exit_code is ExitCode.PATH_SAFETY
        assert nfc_exc.value.reason_code is ReasonCode.PATH_COLLISION

        # Aliased root handles pointing to the same physical directory
        with pytest.raises(DomainError) as alias_exc:
            assert_no_path_collisions(
                [
                    (root_a1.root_id, RawSafeRelPath("settings.json")),
                    (root_a2.root_id, RawSafeRelPath("settings.json")),
                ]
            )
        assert alias_exc.value.exit_code is ExitCode.PATH_SAFETY
        assert alias_exc.value.reason_code is ReasonCode.PATH_COLLISION

        # Distinct physical roots with same relative path are allowed
        assert_no_path_collisions(
            [
                (root_a1.root_id, RawSafeRelPath("settings.json")),
                (root_b.root_id, RawSafeRelPath("settings.json")),
            ]
        )


def test_list_regular_files_and_shell_adapters_and_bootstrap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = build_app_context()
    assert ctx.trust_python_dsl is False
    assert ctx.trust_bundled_hooks is False
    assert ctx.trust_project_stdio_mcp is False
    ctx.unseal_capability.verify()

    with pytest.raises(PermissionError):
        SecretUnsealCapability(_guard=object())

    with open_confined_root(ctx, tmp_path, writable=True) as root:
        assert isinstance(root, DirFdConfinedRoot)
        ctx.fs.write_atomic_cas(
            root, WriteEntry(rel_path=RawSafeRelPath("b/two.txt"), payload=b"2")
        )
        ctx.fs.write_atomic_cas(
            root, WriteEntry(rel_path=RawSafeRelPath("a/one.txt"), payload=b"1")
        )
        assert ctx.fs.list_regular_files(root) == (
            RawSafeRelPath("a/one.txt"),
            RawSafeRelPath("b/two.txt"),
        )
        assert ctx.fs.list_regular_files(root, RawSafeRelPath("a")) == (
            RawSafeRelPath("a/one.txt"),
        )
        assert ctx.fs.list_regular_files(root, RawSafeRelPath("missing")) == ()
    assert root.is_closed is True

    # OsEnvAdapter
    env_adapter = OsEnvAdapter()
    monkeypatch.setenv("ARTAGON_TEST_ENV_KEY", "ok-val")
    assert env_adapter.get(RawEnvVarName("ARTAGON_TEST_ENV_KEY")) == "ok-val"
    assert env_adapter.home_dir() == Path.home()
    assert env_adapter.platform() in ("darwin", "linux", "windows")
    assert detect_os_platform("darwin") == "darwin"
    assert detect_os_platform("linux") == "linux"
    assert detect_os_platform("win32") == "windows"
    with pytest.raises(DomainError) as plat_exc:
        detect_os_platform("plan9")
    assert plat_exc.value.exit_code is ExitCode.IO_CONFIG

    # SubprocessGitAdapter: sanitized env & real temp git repository
    sanitized = build_sanitized_git_env(
        {
            "PATH": "/usr/bin:/bin",
            "GIT_DIR": "/evil/.git",
            "GIT_SSH_COMMAND": "evil",
            "SECRET_TOKEN": "should-not-pass",
        }
    )
    assert "GIT_DIR" not in sanitized
    assert "GIT_SSH_COMMAND" not in sanitized
    assert "SECRET_TOKEN" not in sanitized
    assert sanitized["GIT_TERMINAL_PROMPT"] == "0"
    assert sanitized["LC_ALL"] == "C"

    git_adapter = SubprocessGitAdapter()
    non_git = tmp_path / "non_git"
    non_git.mkdir()
    assert git_adapter.is_git_worktree(non_git) is False
    assert git_adapter.list_tracked_files(non_git) == ()

    repo_dir = tmp_path / "git_repo"
    repo_dir.mkdir()
    git_bin = shutil.which("git")
    assert git_bin is not None
    subprocess.run([git_bin, "init", "-q", str(repo_dir)], check=True)
    (repo_dir / "z.md").write_text("z\n", encoding="utf-8")
    (repo_dir / "a.md").write_text("a\n", encoding="utf-8")
    subprocess.run([git_bin, "-C", str(repo_dir), "add", "z.md", "a.md"], check=True)
    assert git_adapter.is_git_worktree(repo_dir) is True
    assert git_adapter.list_tracked_files(repo_dir) == (
        RawSafeRelPath("a.md"),
        RawSafeRelPath("z.md"),
    )

    # Snapshot helper sanity
    empty = ExistingFileSnapshot(rel_path=RawSafeRelPath("a.md"), exists=False)
    assert empty.exists is False
