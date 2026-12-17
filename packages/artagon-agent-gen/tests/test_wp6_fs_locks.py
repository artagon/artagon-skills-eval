"""WP6 off-worktree flock root locks, two-phase batch CAS, and linkat absent-target creation."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.primitives import RawSafeRelPath
from artagon_agent_gen.domain.result import Error, Ok
from artagon_agent_gen.ports.filesystem import ExistingFileSnapshot, PinnedRootId, WriteEntry
from artagon_agent_gen.shell import _fs_io, _fs_locks
from artagon_agent_gen.shell.fs import DirFdFilesystemAdapter
from artagon_agent_gen.shell.fs_result import ResultFilesystemAdapter

_RID = PinnedRootId(dev=11, ino=22, canonical_root="/nowhere")
_CHILD = textwrap.dedent(
    """
    import sys
    from artagon_agent_gen.ports.filesystem import PinnedRootId
    from artagon_agent_gen.shell._fs_locks import root_write_lock
    rid = PinnedRootId(dev=int(sys.argv[1]), ino=int(sys.argv[2]), canonical_root="/x")
    with root_write_lock(rid, env={"XDG_RUNTIME_DIR": sys.argv[3]}):
        print("locked", flush=True)
        sys.stdin.readline()
    """
)


def _env(base: Path) -> dict[str, str]:
    base.mkdir(exist_ok=True)
    return {"XDG_RUNTIME_DIR": str(base)}


def _assert_conflict(exc: pytest.ExceptionInfo[DomainError]) -> None:
    assert exc.value.exit_code is ExitCode.IO_CONFIG
    assert exc.value.reason_code is ReasonCode.CAS_CONFLICT


def _assert_unsafe(exc: pytest.ExceptionInfo[DomainError]) -> None:
    assert exc.value.exit_code is ExitCode.PATH_SAFETY
    assert exc.value.reason_code is ReasonCode.PATH_SAFETY_VIOLATION


def test_lock_base_dir_precedence() -> None:
    xdg = _fs_locks.lock_base_dir({"XDG_RUNTIME_DIR": "/run/u", "TMPDIR": "/t"})
    assert xdg == ("/run/u", ("ag", "locks"))
    # A06: process TMPDIR must NOT split lock identity across cooperating writers.
    rel_xdg_base, rel_xdg_subdirs = _fs_locks.lock_base_dir(
        {"XDG_RUNTIME_DIR": "rel", "TMPDIR": "/custom/tmp"}
    )
    assert rel_xdg_base != "/custom/tmp"
    assert rel_xdg_base in ("/tmp", "/private/tmp")
    assert rel_xdg_subdirs == (f"ag-{os.geteuid()}", "locks")
    base_a, subdirs_a = _fs_locks.lock_base_dir({"TMPDIR": "/tmp/a"})
    base_b, subdirs_b = _fs_locks.lock_base_dir({"TMPDIR": "/tmp/b"})
    assert (base_a, subdirs_a) == (base_b, subdirs_b)
    assert os.path.isabs(base_a)
    assert subdirs_a == (f"ag-{os.geteuid()}", "locks")


def test_lock_dirs_private_and_lockfile_never_unlinked(tmp_path: Path) -> None:
    env = _env(tmp_path / "run")
    with _fs_locks.root_write_lock(_RID, env=env):
        lock_dir = tmp_path / "run" / "ag" / "locks"
        for d in (lock_dir.parent, lock_dir):
            st = d.lstat()
            assert stat.S_ISDIR(st.st_mode)
            assert stat.S_IMODE(st.st_mode) & 0o077 == 0
        lock_file = lock_dir / "11-22.lock"
        ino = lock_file.lstat().st_ino
        # Same-process second acquisition contends (flock is per open file description).
        with pytest.raises(DomainError) as exc, _fs_locks.root_write_lock(_RID, env=env):
            pass
        _assert_conflict(exc)
    assert lock_file.lstat().st_ino == ino
    with _fs_locks.root_write_lock(_RID, env=env):
        pass
    assert lock_file.lstat().st_ino == ino


def test_lock_dir_wrong_mode_symlink_and_owner_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wide = tmp_path / "wide"
    (wide / "ag").mkdir(parents=True)
    (wide / "ag").chmod(0o755)
    with pytest.raises(DomainError) as mode_exc, _fs_locks.root_write_lock(_RID, env=_env(wide)):
        pass
    _assert_unsafe(mode_exc)

    linked = tmp_path / "linked"
    linked.mkdir()
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    (linked / "ag").symlink_to(real)
    with pytest.raises(DomainError) as link_exc, _fs_locks.root_write_lock(_RID, env=_env(linked)):
        pass
    _assert_unsafe(link_exc)

    monkeypatch.setattr(_fs_locks, "_current_euid", lambda: os.geteuid() + 1)
    with (
        pytest.raises(DomainError) as own_exc,
        _fs_locks.root_write_lock(_RID, env=_env(tmp_path / "own")),
    ):
        pass
    _assert_unsafe(own_exc)


def test_lockfile_symlink_rejected(tmp_path: Path) -> None:
    env = _env(tmp_path / "run")
    with _fs_locks.root_write_lock(_RID, env=env):
        pass
    lock_file = tmp_path / "run" / "ag" / "locks" / "11-22.lock"
    lock_file.unlink()
    lock_file.symlink_to(tmp_path / "elsewhere.lock")
    with pytest.raises(DomainError) as exc, _fs_locks.root_write_lock(_RID, env=env):
        pass
    _assert_unsafe(exc)


def test_child_process_holding_lock_causes_cas_conflict(tmp_path: Path) -> None:
    env = _env(tmp_path / "run")
    proc = subprocess.Popen(
        [sys.executable, "-c", _CHILD, "11", "22", env["XDG_RUNTIME_DIR"]],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert proc.stdin is not None
    assert proc.stdout is not None
    try:
        assert proc.stdout.readline().strip() == "locked"
        with pytest.raises(DomainError) as exc, _fs_locks.root_write_lock(_RID, env=env):
            pass
        _assert_conflict(exc)
    finally:
        proc.stdin.write("\n")
        proc.stdin.close()
        assert proc.wait(timeout=30) == 0
        proc.stdout.close()
    with _fs_locks.root_write_lock(_RID, env=env):
        pass


def _swap_after_flock(monkeypatch: pytest.MonkeyPatch, lock_file: Path, times: int) -> list[int]:
    real = _fs_locks._flock_nb
    calls: list[int] = []

    def _flock_then_swap(fd: int) -> None:
        real(fd)
        calls.append(fd)
        if len(calls) <= times:
            fresh = lock_file.with_name("fresh.tmp")
            fresh.write_bytes(b"")
            fresh.chmod(0o600)
            os.replace(fresh, lock_file)

    monkeypatch.setattr(_fs_locks, "_flock_nb", _flock_then_swap)
    return calls


def test_inode_swap_retries_once_then_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _env(tmp_path / "run")
    lock_file = tmp_path / "run" / "ag" / "locks" / "11-22.lock"
    calls = _swap_after_flock(monkeypatch, lock_file, times=1)
    with _fs_locks.root_write_lock(_RID, env=env):
        assert len(calls) == 2  # first inode swapped away, retry locked the live inode
    monkeypatch.undo()
    calls = _swap_after_flock(monkeypatch, lock_file, times=99)
    with pytest.raises(DomainError) as exc, _fs_locks.root_write_lock(_RID, env=env):
        pass
    _assert_conflict(exc)
    assert len(calls) == 2


def _absent(rel: str) -> ExistingFileSnapshot:
    return ExistingFileSnapshot(rel_path=RawSafeRelPath(rel), exists=False)


def _entry(rel: str, payload: bytes, expected: ExistingFileSnapshot | None) -> WriteEntry:
    return WriteEntry(rel_path=RawSafeRelPath(rel), payload=payload, expected_snapshot=expected)


def _tmp_leftovers(root: Path) -> list[Path]:
    return list(root.rglob(".*.tmp"))


def _work(tmp_path: Path, files: dict[str, bytes] | None = None) -> Path:
    work = tmp_path / "work"
    work.mkdir()
    for name, data in (files or {}).items():
        (work / name).write_bytes(data)
    return work


def test_batch_creates_and_replaces_under_lock(tmp_path: Path) -> None:
    work = _work(tmp_path, {"old.txt": b"old"})
    env = _env(tmp_path / "run")
    fs = DirFdFilesystemAdapter()
    with fs.open_root(work, writable=True) as root:
        old = fs.read_regular_snapshot(root, RawSafeRelPath("old.txt"))
        entries = [
            _entry("old.txt", b"new", old),
            _entry("nested/fresh.txt", b"fresh", _absent("nested/fresh.txt")),
            _entry("free.txt", b"free", None),
        ]
        fs.verify_batch_preconditions(root, entries)
        snaps = fs.write_batch_atomic_cas(root, entries, lock_env=env)
    assert [s.content for s in snaps] == [b"new", b"fresh", b"free"]
    assert (work / "old.txt").read_bytes() == b"new"
    assert (work / "nested" / "fresh.txt").read_bytes() == b"fresh"
    assert (work / "nested" / "fresh.txt").stat().st_nlink == 1
    assert snaps[1].ino == (work / "nested" / "fresh.txt").stat().st_ino
    assert _tmp_leftovers(work) == []
    assert (tmp_path / "run" / "ag" / "locks").is_dir()
    assert not (work / "ag").exists()  # lock lives off-worktree


def test_batch_preverify_fails_before_any_byte_written(tmp_path: Path) -> None:
    work = _work(tmp_path, {"b.txt": b"v1", "exists.txt": b"keep"})
    fs = DirFdFilesystemAdapter()
    with fs.open_root(work, writable=True) as root:
        stale = fs.read_regular_snapshot(root, RawSafeRelPath("b.txt"))
        (work / "b.txt").write_bytes(b"v2-concurrent")
        entries = [
            _entry("a/new.txt", b"A", _absent("a/new.txt")),
            _entry("b.txt", b"B", stale),
        ]
        with pytest.raises(DomainError) as exc:
            fs.write_batch_atomic_cas(root, entries, lock_env=_env(tmp_path / "run"))
        _assert_conflict(exc)
        dup = [_entry("x.txt", b"1", None), _entry("x.txt", b"2", None)]
        with pytest.raises(DomainError) as dup_exc:
            fs.verify_batch_preconditions(root, dup)
        assert dup_exc.value.reason_code is ReasonCode.PATH_COLLISION
        present = [_entry("exists.txt", b"x", _absent("exists.txt"))]
        with pytest.raises(DomainError) as present_exc:
            fs.verify_batch_preconditions(root, present)
        _assert_conflict(present_exc)
    assert (work / "exists.txt").read_bytes() == b"keep"
    assert not (work / "a").exists()
    assert (work / "b.txt").read_bytes() == b"v2-concurrent"
    assert _tmp_leftovers(work) == []


def test_absent_target_race_linkat_eexist_is_cas_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = _work(tmp_path)
    real_link = os.link

    def _racing_link(src: str, dst: str, **kwargs: int | bool) -> None:
        (work / "race.txt").write_bytes(b"concurrent creator")  # creator wins the window
        real_link(src, dst, **kwargs)

    monkeypatch.setattr(_fs_io.os, "link", _racing_link)
    fs = DirFdFilesystemAdapter()
    with fs.open_root(work, writable=True) as root, pytest.raises(DomainError) as exc:
        fs.write_batch_atomic_cas(
            root,
            [_entry("race.txt", b"mine", _absent("race.txt"))],
            lock_env=_env(tmp_path / "run"),
        )
    _assert_conflict(exc)
    assert (work / "race.txt").read_bytes() == b"concurrent creator"
    assert _tmp_leftovers(work) == []


def test_batch_refused_while_root_locked(tmp_path: Path) -> None:
    work = _work(tmp_path)
    env = _env(tmp_path / "run")
    fs = DirFdFilesystemAdapter()
    with fs.open_root(work, writable=True) as root:
        with _fs_locks.root_write_lock(root.root_id, env=env), pytest.raises(DomainError) as exc:
            fs.write_batch_atomic_cas(root, [_entry("a.txt", b"a", None)], lock_env=env)
        _assert_conflict(exc)
        with fs.open_root(work, writable=False) as ro_root, pytest.raises(DomainError) as ro_exc:
            fs.write_batch_atomic_cas(ro_root, [_entry("a.txt", b"a", None)], lock_env=env)
        assert ro_exc.value.reason_code is ReasonCode.IO_CONFIG_ERROR
    assert not (work / "a.txt").exists()


def test_result_adapter_write_batch_cas(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work = _work(tmp_path)
    monkeypatch.setenv("XDG_RUNTIME_DIR", _env(tmp_path / "run")["XDG_RUNTIME_DIR"])
    rfs = ResultFilesystemAdapter()
    opened = rfs.open_write_root(work)
    assert isinstance(opened, Ok)
    root = opened.ok
    try:
        ok = rfs.write_batch_cas(root, [_entry("a.txt", b"a", _absent("a.txt"))])
        assert isinstance(ok, Ok)
        assert ok.ok[0].content == b"a"
        err = rfs.write_batch_cas(root, [_entry("a.txt", b"b", _absent("a.txt"))])
        assert isinstance(err, Error)
        assert err.error.reason_code is ReasonCode.CAS_CONFLICT
    finally:
        rfs.close_root(root)
    assert (work / "a.txt").read_bytes() == b"a"
