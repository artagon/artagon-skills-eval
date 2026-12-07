"""Candidate patches preserve frontmatter and never modify the source."""

from __future__ import annotations

from pathlib import Path

import pytest
from expression import NOTHING, Error, Ok, Some
from hypothesis import given, strategies as st

from artagon_eval_core.ports.fakes import make_fake_runtime_deps
from artagon_eval_core.runtime.patch import stage_promotion_patch
from artagon_eval_core.shell.custody_fs import PosixFilesystemPort
from artagon_eval_skillopt.patch_merge import MAX_SKILL_BYTES, merge_skill_patch


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (b"---\nname: demo\n---\n# A\n", b"---\nname: other\n---\n# A\n"),
        (b"---\nname: demo\n---\n# A\n", b"# A\n"),
        (b"# A\n", b"---\nname: demo\n---\n# A\n"),
        (b"---\nname: demo\n", b"---\nname: demo\n"),
        (b"ok", b"\xff"),
        (b"\xff", b"ok"),
        (b"ok", b"a\0b"),
        (b"ok", b"x" * (MAX_SKILL_BYTES + 1)),
        (b"ok", b"```\n# not a heading\n"),
    ],
)
def test_rejects_invalid_candidates(before: bytes, after: bytes) -> None:
    result = merge_skill_patch(
        make_fake_runtime_deps().fs, Path("/repo"), "skills/demo/SKILL.md", before, after
    )
    assert isinstance(result, Error)


def test_stage_preserves_source_and_confines_output(tmp_path: Path) -> None:
    fs = PosixFilesystemPort()
    target = "skills/demo/SKILL.md"
    source = tmp_path / target
    source.parent.mkdir(parents=True)
    before = b"---\r\nname: demo\r\n---\r\n# One\r\nold\r\n# Two\r\nkeep\r\n"
    after = before.replace(b"old", b"new")
    _ = source.write_bytes(before)
    result = merge_skill_patch(fs, tmp_path, target, before, after)
    assert isinstance(result, Ok)
    assert isinstance(result.ok, Some)
    patch = result.ok.value
    assert patch.before.encode() == before
    assert patch.after.encode() == after
    run = fs.confine_scratch_dir(tmp_path, "scratch/skill-eval/run-1", create=True)
    assert isinstance(run, Ok)
    staged = stage_promotion_patch(fs, tmp_path, run.ok, patch)
    assert isinstance(staged, Ok)
    assert staged.ok.parent == run.ok.path
    assert staged.ok.stat().st_mode & 0o777 == 0o600
    assert source.read_bytes() == before
    assert staged.ok.read_bytes() == patch.diff.encode("utf-8")


def test_rejects_escaped_or_symlink_target(tmp_path: Path) -> None:
    fs = PosixFilesystemPort()
    outside = tmp_path / "outside"
    outside.mkdir()
    (tmp_path / "skills").symlink_to(outside, target_is_directory=True)
    assert merge_skill_patch(fs, tmp_path, "../outside/SKILL.md", b"a", b"b").is_error()
    assert merge_skill_patch(fs, tmp_path, "skills/demo/SKILL.md", b"a", b"b").is_error()


@pytest.mark.property
@given(
    st.text(
        alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters="\x00"),
        max_size=200,
    )
)
def test_identical_valid_candidates_are_noop(body: str) -> None:
    # Prefix every generated line to avoid accidental fence delimiters.
    payload = (
        "---\nname: demo\n---\n" + "".join("text " + line + "\n" for line in body.splitlines())
    ).encode()
    result = merge_skill_patch(
        make_fake_runtime_deps().fs, Path("/repo"), "skills/demo/SKILL.md", payload, payload
    )
    assert result == Ok(NOTHING)
