"""Exercise the public skills CLI with confined directories, specs and archives."""

from __future__ import annotations

import gzip
import io
import json
import tarfile
import zipfile
from pathlib import Path

import pytest
from typer.testing import CliRunner

from artagon_agent_gen.cli.commands.skills import skills_app
from artagon_agent_gen.domain.errors import DomainError, ReasonCode
from artagon_agent_gen.shell.skills.archive import extract_entries
from artagon_agent_gen.shims.paths import collision_key

RUN = CliRunner()
BODY = "---\nname: manual\ndescription: Use when reviewing operating manuals.\n---\n\n# Manual\n"


def _run(*args: str, code: int = 0) -> dict[str, object]:
    result = RUN.invoke(skills_app, [*args, "--format", "json"])
    assert result.exit_code == code, (result.output, result.exception)
    doc: dict[str, object] = json.loads(result.stdout)
    return doc


@pytest.mark.parametrize(
    ("a", "b"),
    [("é", "e\u0301"), ("ß", "SS"), ("\u03c2", "\u03c3"), ("\u0345\u0301", "\u0301\u0345")],
)
def test_canonical_caseless_paths(a: str, b: str) -> None:
    assert collision_key(1, 2, a) == collision_key(1, 2, b)


@pytest.mark.parametrize(
    ("fmt", "ext"), [("zip", ".zip"), ("tar.gz", ".tgz"), ("tar.gz", ".tar.gz")]
)
def test_filter_validate_unpack(tmp_path: Path, fmt: str, ext: str) -> None:
    source = tmp_path / "source" / "manual"
    source.mkdir(parents=True)
    (source / "SKILL.md").write_text(BODY)
    (source / "evals").mkdir()
    (source / "evals" / "data.json").write_text("{}")
    (source / "notes.txt").write_text("notes")
    archive = tmp_path / ("bundle" + ext)
    packed = _run(
        "pack",
        str(source),
        "-o",
        str(archive),
        "--archive-format",
        fmt,
        "--prefix",
        "manual",
        "--profile",
        "upload",
        "--exclude",
        "*.txt",
        "--exclude",
        "extra",
    )
    assert packed["entries"] == ["manual/SKILL.md"]
    assert _run("validate", str(source), str(archive), "--profile", "spec")["ok"]
    assert _run("validate", str(source.parent), "--recursive", "--profile", "spec")["ok"]
    out = tmp_path / "unpacked"
    assert _run("unpack", str(archive), "-o", str(out), "--validate-profile", "spec")[
        "written"
    ] == ["manual/SKILL.md"]
    assert (out / "manual" / "SKILL.md").read_text() == BODY
    (source / "SKILL.md").write_text("no frontmatter")
    _run("pack", str(source), "-o", str(archive), "--archive-format", fmt)
    _run("unpack", str(archive), "-o", str(out), "--validate-profile", "spec", code=2)
    assert (out / "manual" / "SKILL.md").read_text() == BODY
    assert not (out / "SKILL.md").exists()


def _tar(headers: dict[str, str]) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as tf:
        info = tarfile.TarInfo("manual/SKILL.md")
        info.pax_headers = headers
        tf.addfile(info)
    return raw.getvalue()


def test_extended_headers_and_complete_gzip_validation() -> None:
    raw = _tar(
        {"SCHILY.xattr.user.test": "ok", "LIBARCHIVE.xattr.test": "ok", "atime": "1", "ctime": "2"}
    )
    assert len(extract_entries(raw, "tar.gz")) == 1
    for data, reason in (
        (_tar({"GNU.sparse.test": "1"}), ReasonCode.POLICY_VIOLATION),
        (raw[:-3], ReasonCode.VALIDATION_FAILED),
        (raw + gzip.compress(b"unexpected"), ReasonCode.VALIDATION_FAILED),
        (raw + gzip.compress(bytes(100_000)), ReasonCode.POLICY_VIOLATION),
    ):
        with pytest.raises(DomainError) as caught:
            extract_entries(data, "tar.gz", max_entries=1, max_uncompressed_bytes=1024)
        assert caught.value.reason_code is reason


def test_zip_compression_allowlist() -> None:
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w", compression=zipfile.ZIP_BZIP2) as archive:
        archive.writestr("SKILL.md", BODY)
    with pytest.raises(DomainError) as caught:
        extract_entries(raw.getvalue(), "zip")
    assert caught.value.reason_code is ReasonCode.POLICY_VIOLATION


def test_spec_sidecar_drift_and_apm(tmp_path: Path) -> None:
    path = tmp_path / "skills.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": "skill-gen/v1",
                "name": "manual",
                "skills": [
                    {
                        "frontmatter": {
                            "name": "manual",
                            "description": "Use when reviewing operating manuals.",
                        },
                        "body": {"kind": "markdown", "markdown": "# Manual"},
                        "sidecar": {"policy": {"allow_implicit_invocation": True}},
                    }
                ],
            }
        )
    )
    out = tmp_path / "package"
    args = (str(path), "-o", str(out), "--targets", "agent_skills")
    assert _run("validate", str(path), "--profile", "spec")["ok"]
    assert _run("compile", *args, "--dry-run", "--diff", "--stat")["stat"] == {"missing": 2}
    assert not out.exists()
    _run("compile", *args)
    assert (out / "skills/manual/agents/openai.yaml").is_file()
    (out / "skills/manual/SKILL.md").write_text("old")
    assert _run("check", *args, "--stat", "--no-diff", code=10)["stat"] == {"modified": 1}
    manifest = out / "apm.yml"
    manifest.write_text(
        "name: manual\nversion: 1.0.0\nincludes: [skills]\ntargets: [agent-skills]\n"
    )
    apm_out = tmp_path / "metadata"
    apm_args = (str(manifest), "-o", str(apm_out))
    _run("apm", "validate", *apm_args)
    _run("apm", "compile", *apm_args, "--dry-run", "--stat")
    assert not apm_out.exists()
    _run("apm", "check", *apm_args, code=10)
    _run("apm", "compile", *apm_args)
    assert sorted(p.name for p in apm_out.iterdir()) == [
        "apm.exports.json",
        "apm.lock.yaml",
        "apm.yml",
    ]
    _run("apm", "check", *apm_args, "--no-diff")


def test_sparse_metadata_and_file_directory_conflict() -> None:
    with pytest.raises(DomainError) as caught:
        extract_entries(_tar({"GNU.sparse.map": "0,0"}), "tar.gz")
    assert caught.value.reason_code is ReasonCode.POLICY_VIOLATION
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("MANUAL", "file")
        archive.writestr("manual/SKILL.md", BODY)
    with pytest.raises(DomainError) as collision:
        extract_entries(buf.getvalue(), "zip")
    assert collision.value.reason_code is ReasonCode.PATH_COLLISION
