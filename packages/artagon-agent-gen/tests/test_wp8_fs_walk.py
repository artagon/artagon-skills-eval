"""WP8 iterative depth-64 confined walk: WalkReport, special files, report/reject modes."""

from __future__ import annotations

import os
import socket
import stat
from collections.abc import Iterator
from pathlib import Path

import pytest

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.primitives import RawSafeRelPath
from artagon_agent_gen.domain.result import Error, Ok
from artagon_agent_gen.shell import _fs_walk
from artagon_agent_gen.shell.fs import DirFdFilesystemAdapter, SkippedEntry, WalkReport
from artagon_agent_gen.shell.fs_result import ResultFilesystemAdapter


def _open_fd_count() -> int:
    return len(os.listdir("/dev/fd"))


def _make_tree(root: Path, outside: Path, monkeypatch: pytest.MonkeyPatch) -> socket.socket:
    (root / "a.txt").write_bytes(b"a")
    sub = root / "sub"
    sub.mkdir()
    (sub / "b.txt").write_bytes(b"b")
    os.mkfifo(sub / "pipe")
    target = outside / "target.txt"
    target.write_bytes(b"t")
    os.link(target, sub / "hard.txt")
    (root / "link.txt").symlink_to(target)
    monkeypatch.chdir(sub)  # AF_UNIX sun_path is short on macOS; bind relatively.
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.bind("sock")
    return sock


@pytest.fixture
def special_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    sock = _make_tree(root, outside, monkeypatch)
    monkeypatch.chdir(tmp_path)
    yield root
    sock.close()


def test_report_mode_collects_every_special_kind(special_tree: Path) -> None:
    fs = DirFdFilesystemAdapter()
    with fs.open_root(special_tree) as root:
        report = fs.walk_report(root)
    assert report.files == (RawSafeRelPath("a.txt"), RawSafeRelPath("sub/b.txt"))
    assert report.skipped == (
        SkippedEntry(RawSafeRelPath("link.txt"), "symlink"),
        SkippedEntry(RawSafeRelPath("sub/hard.txt"), "hardlink"),
        SkippedEntry(RawSafeRelPath("sub/pipe"), "fifo"),
        SkippedEntry(RawSafeRelPath("sub/sock"), "socket"),
    )


@pytest.mark.parametrize(
    ("victim", "reason"),
    [
        pytest.param("link.txt", ReasonCode.SYMLINK_REJECTED, id="symlink"),
        pytest.param("sub/hard.txt", ReasonCode.HARDLINK_REJECTED, id="hardlink"),
        pytest.param("sub/pipe", ReasonCode.SPECIAL_FILE_REJECTED, id="fifo"),
        pytest.param("sub/sock", ReasonCode.SPECIAL_FILE_REJECTED, id="socket"),
    ],
)
def test_reject_mode_fails_closed_per_kind(
    special_tree: Path, victim: str, reason: ReasonCode
) -> None:
    keep = {"link.txt", "sub/hard.txt", "sub/pipe", "sub/sock"} - {victim}
    for rel in keep:
        (special_tree / rel).unlink()
    fs = DirFdFilesystemAdapter()
    with fs.open_root(special_tree) as root:
        before = _open_fd_count()
        with pytest.raises(DomainError) as exc:
            fs.walk_report(root, mode="reject")
        assert _open_fd_count() == before  # every stacked dir fd closed on failure
    assert exc.value.exit_code is ExitCode.PATH_SAFETY
    assert exc.value.reason_code is reason


def test_list_regular_files_keeps_v21_contract(special_tree: Path) -> None:
    fs = DirFdFilesystemAdapter()
    with fs.open_root(special_tree) as root:
        with pytest.raises(DomainError) as exc:
            fs.list_regular_files(root)
        assert exc.value.reason_code is ReasonCode.SYMLINK_REJECTED
        (special_tree / "link.txt").unlink()
        # FIFOs, sockets, and hardlinks stay silently excluded.
        assert fs.list_regular_files(root) == (
            RawSafeRelPath("a.txt"),
            RawSafeRelPath("sub/b.txt"),
        )
        assert fs.list_regular_files(root, RawSafeRelPath("sub")) == (RawSafeRelPath("sub/b.txt"),)
        assert fs.list_regular_files(root, RawSafeRelPath("missing")) == ()


def _nest(base: Path, depth: int) -> Path:
    cur = base
    for _ in range(depth):
        cur = cur / "d"
    cur.mkdir(parents=True)
    (cur / "leaf.txt").write_bytes(b"x")
    return cur


def test_depth_64_allowed_and_depth_65_rejected(tmp_path: Path) -> None:
    ok_root = tmp_path / "ok"
    deep_root = tmp_path / "deep"
    _nest(ok_root, _fs_walk.MAX_WALK_DEPTH)
    _nest(deep_root, _fs_walk.MAX_WALK_DEPTH + 1)
    fs = DirFdFilesystemAdapter()
    with fs.open_root(ok_root) as root:
        files = fs.walk_report(root, mode="reject").files
    assert files == (RawSafeRelPath("/".join(["d"] * 64 + ["leaf.txt"])),)
    with fs.open_root(deep_root) as root:
        before = _open_fd_count()
        for mode in ("report", "reject"):
            with pytest.raises(DomainError) as exc:
                fs.walk_report(root, mode=mode)
            assert exc.value.exit_code is ExitCode.PATH_SAFETY
            assert exc.value.reason_code is ReasonCode.PATH_SAFETY_VIOLATION
        assert _open_fd_count() == before


def test_depth_is_relative_to_rel_dir(tmp_path: Path) -> None:
    _nest(tmp_path / "top", _fs_walk.MAX_WALK_DEPTH)
    fs = DirFdFilesystemAdapter()
    with fs.open_root(tmp_path) as root:
        report = fs.walk_report(root, RawSafeRelPath("top"))
    assert len(report.files) == 1
    assert str(report.files[0]).startswith("top/d/")


def _fake_stat(mode: int, nlink: int = 1) -> os.stat_result:
    return os.stat_result((mode, 1, 1, nlink, 0, 0, 0, 0, 0, 0))


@pytest.mark.parametrize(
    ("mode", "nlink", "expected"),
    [
        pytest.param(stat.S_IFCHR | 0o600, 1, "char_device", id="char"),
        pytest.param(stat.S_IFBLK | 0o600, 1, "block_device", id="block"),
        pytest.param(0, 1, "other", id="other"),
        pytest.param(stat.S_IFREG | 0o644, 3, "hardlink", id="hardlink"),
        pytest.param(stat.S_IFREG | 0o644, 1, None, id="regular"),
    ],
)
def test_skip_kind_classifies_devices_and_unknown(
    mode: int, nlink: int, expected: str | None
) -> None:
    assert _fs_walk._skip_kind(_fake_stat(mode, nlink)) == expected


def test_reject_maps_devices_to_special_file() -> None:
    for kind in ("char_device", "block_device", "other"):
        err = _fs_walk._reject(kind)
        assert err.exit_code is ExitCode.PATH_SAFETY
        assert err.reason_code is ReasonCode.SPECIAL_FILE_REJECTED
        assert err.details["kind"] == kind


def test_result_adapter_walk_report(special_tree: Path) -> None:
    rfs = ResultFilesystemAdapter()
    opened = rfs.open_read_root(special_tree)
    assert isinstance(opened, Ok)
    root = opened.ok
    try:
        reported = rfs.walk_report(root)
        assert isinstance(reported, Ok)
        assert isinstance(reported.ok, WalkReport)
        assert len(reported.ok.skipped) == 4
        rejected = rfs.walk_report(root, None, "reject")
        assert isinstance(rejected, Error)
        assert rejected.error.exit_code is ExitCode.PATH_SAFETY
    finally:
        rfs.close_root(root)
