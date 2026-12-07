"""Exercise the public renderer, file generation, and the canonical execution corpus."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
import yaml
from expression import Error, Ok
from hypothesis import given, strategies as st

from artagon_eval_core.domain.errors import EvalResult, IsolationTamperError, SchemaUsageError
from artagon_eval_core.domain.primitives import RedactedStr
from artagon_eval_skills.generator import emit_skill_eval_artifacts, generate_repo_skill_evals

CORPUS = Path(__file__).parent / "fixtures" / "skill_eval_execution"
VALID = CORPUS / "valid" / "exec-basic"


def _ok[T](result: EvalResult[T]) -> T:
    assert isinstance(result, Ok), result
    return result.ok


def _skill(root: Path, layout: str = "skills") -> Path:
    return Path(shutil.copytree(VALID, root / layout / "exec-basic"))


def _snapshot(root: Path) -> dict[Path, tuple[bytes, int]]:
    return {
        p.relative_to(root): (p.read_bytes(), p.stat().st_mtime_ns)
        for p in root.rglob("*")
        if p.is_file()
    }


def test_all_47_files_match_canonical_sha256_manifest() -> None:
    files = sorted(p for p in CORPUS.rglob("*") if p.is_file())
    assert len(files) == 47
    manifest = "".join(
        f"{p.relative_to(CORPUS).as_posix()}\t{hashlib.sha256(p.read_bytes()).hexdigest()}\n"
        for p in files
    )
    assert hashlib.sha256(manifest.encode()).hexdigest() == (
        "0fbc6247605c1bbeeab65569d9b9963995f05970d34e1717d407b74c7e6291e8"
    )


def test_canonical_mixed_suite_separates_tiers_and_splits() -> None:
    files = _ok(emit_skill_eval_artifacts(VALID))
    suite = yaml.safe_load(files["evals/eval.yaml"])
    assert suite["tasks"] == [
        "tasks/exec-basic-01.yaml",
        "tasks/exec-basic-02.yaml",
        "tasks/exec-basic-exec-01.yaml",
        "tasks/exec-basic-exec-02.yaml",
    ]
    holdout = yaml.safe_load(files["evals/eval.holdout.yaml"])
    assert holdout["tasks"] == ["tasks/exec-basic-03.yaml", "tasks/exec-basic-exec-03.yaml"]
    execution = yaml.safe_load(files["evals/tasks/exec-basic-exec-03.yaml"])
    assert execution["description"] == "Confirms enabled=true and two keys."
    assert execution["inputs"]["files"] == [
        {"path": "fixtures/sample.txt"},
        {"path": "fixtures/nested/config.json"},
        {"path": "fixtures/generated-note.txt", "content": "inline=ok\n"},
    ]
    assert "tier:execution" in execution["tags"]
    triggers = yaml.safe_load(files["evals/trigger_tests.yaml"])
    assert len(triggers["should_trigger_prompts"]) == 4
    assert len(triggers["should_not_trigger_prompts"]) == 4


@pytest.mark.parametrize("name", sorted(p.name for p in (CORPUS / "invalid").iterdir()))
def test_rejects_canonical_invalid_execution_sources(tmp_path: Path, name: str) -> None:
    skill = Path(shutil.copytree(CORPUS / "invalid" / name, tmp_path / name))
    manifest = json.loads((CORPUS / "manifest.json").read_text())
    description = next(
        row for row in manifest["cases"] if row["skill_rel_dir"] == f"invalid/{name}"
    )
    for link in description["symlinks"]:
        (skill / link["link"]).symlink_to(link["target"])
    result = emit_skill_eval_artifacts(skill)
    assert isinstance(result, Error)
    if description["expected_reason"] == "symlink":
        assert isinstance(result.error, IsolationTamperError)


def _build_source(root: Path, sample: str, splits: tuple[str, str, str]) -> Path:
    skill = root / "skills" / "demo"
    folder = skill / "evals"
    folder.mkdir(parents=True)
    cases = [
        {
            "id": index,
            "split": split,
            "task_family": f"family-{index}",
            "prompt": f"case-{index} {sample}",
            "expected_output": sample,
            "expectations": [f"expectation-{index} {sample}"],
        }
        for index, split in enumerate(splits, 1)
    ]
    source = {"skill_name": "demo", "contract_version": "artagon/skill-evals/v2", "evals": cases}
    (folder / "evals.json").write_text(json.dumps(source), encoding="utf-8")
    triggers = [
        {
            "query": f"trigger-{index} {sample}",
            "should_trigger": index != 2,
            "split": split,
        }
        for index, split in enumerate(splits, 1)
    ]
    (folder / "trigger-evals.json").write_text(json.dumps(triggers), encoding="utf-8")
    return skill


@pytest.mark.property
@given(
    text=st.text(st.characters(exclude_categories=("Cs",)), max_size=50),
    train=st.sampled_from(("train", "development")),
    val=st.sampled_from(("val", "selection")),
    test=st.sampled_from(("test", "holdout")),
)
def test_round_trip_idempotence_quarantine_and_drift(
    text: str, train: str, val: str, test: str
) -> None:
    with TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        sample = "sample: " + text + " é"
        skill = _build_source(root, sample, (train, val, test))
        files = _ok(emit_skill_eval_artifacts(skill))
        assert files == _ok(emit_skill_eval_artifacts(skill))
        for path, content in files.items():
            if path.endswith(".yaml"):
                assert isinstance(yaml.safe_load(content), dict)
        suite = yaml.safe_load(files["evals/eval.yaml"])
        assert suite["config"]["model"] == "default"
        for index, split in enumerate(("train", "val", "test"), 1):
            task = yaml.safe_load(files[f"evals/tasks/demo-{index:02d}.yaml"])
            assert task["inputs"]["prompt"].startswith(f"case-{index} {sample}\n\n")
            assert task["description"] == sample
            assert f"split:{split}" in task["tags"]
            assert f"expectation-{index} {sample}" in task["graders"][1]["config"]["prompt"]
        opt = json.loads(files["evals/tasks.skillopt.json"])
        assert [(r["id"], r["split"]) for r in opt["tasks"]] == [
            ("demo-01", "train"),
            ("demo-02", "val"),
        ]
        assert "expectation-3 " not in files["evals/tasks.skillopt.json"]
        assert "trigger-3 " not in files["evals/trigger_tests.yaml"]
        assert "trigger-3 " in files["evals/trigger_tests.holdout.yaml"]
        assert "é" in files["evals/tasks.skillopt.json"]
        assert files["evals/tasks.skillopt.json"].endswith("\n")
        first = _ok(generate_repo_skill_evals(root))
        assert len(first.files_written) == len(files)
        before = _snapshot(root)
        assert _ok(generate_repo_skill_evals(root)).files_written == ()
        checked = _ok(generate_repo_skill_evals(root, check=True))
        assert checked.check_only
        assert checked.files_written == ()
        assert checked.files_unchanged == first.files_written
        assert _snapshot(root) == before
        target = skill / "evals/eval.yaml"
        target.write_bytes(target.read_bytes().replace(b"\n", b"\r\n"))
        drift = generate_repo_skill_evals(root, check=True)
        assert isinstance(drift, Error)
        assert drift.error.details["paths"] == (target.relative_to(root).as_posix(),)


def test_both_layouts_and_explicit_skills_dir(tmp_path: Path) -> None:
    first = _skill(tmp_path)
    second = _skill(tmp_path, "plugins/tools/skills")
    receipt = _ok(generate_repo_skill_evals(tmp_path))
    assert receipt.skills_processed == 2
    selected = _ok(generate_repo_skill_evals(tmp_path, skills_dir=second.parent, check=True))
    assert selected.skills_processed == 1
    for path in (first, second):
        files = _ok(emit_skill_eval_artifacts(path))
        assert all(
            (path / name).read_bytes() == content.encode() for name, content in files.items()
        )


def test_check_lists_all_drift_and_preserves_tree(tmp_path: Path) -> None:
    skill = _skill(tmp_path)
    _ok(generate_repo_skill_evals(tmp_path))
    missing = skill / "evals/trigger_tests.yaml"
    missing.unlink()
    changed = skill / "evals/eval.yaml"
    changed.write_bytes(b"\xff")
    unexpected = skill / "evals/tasks/orphan.yaml"
    unexpected.write_text("unmanaged")
    before = _snapshot(tmp_path)
    result = generate_repo_skill_evals(tmp_path, check=True)
    assert isinstance(result, Error)
    err = result.error
    assert isinstance(err, SchemaUsageError)
    assert err.reason_code == "generated_eval_drift"
    paths = tuple(
        sorted(p.relative_to(tmp_path).as_posix() for p in (changed, missing, unexpected))
    )
    assert err.details["paths"] == paths
    assert isinstance(err.message, RedactedStr)
    assert all(path in str(err.message) for path in paths)
    assert _snapshot(tmp_path) == before
    receipt = _ok(generate_repo_skill_evals(tmp_path))
    assert receipt.ok is False
    assert receipt.files_written == tuple(
        sorted(p.relative_to(tmp_path).as_posix() for p in (changed, missing))
    )
    assert unexpected.read_text() == "unmanaged"


def test_check_missing_artifacts_creates_no_directories(tmp_path: Path) -> None:
    skill = _build_source(tmp_path, "sample", ("train", "val", "test"))
    before = _snapshot(tmp_path)
    assert isinstance(generate_repo_skill_evals(tmp_path, check=True), Error)
    assert not (skill / "evals/tasks").exists()
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("check", [True, False])
@pytest.mark.parametrize(
    "relative", [".", "evals", "evals/tasks", "evals/eval.yaml", "evals/evals.json"]
)
def test_rejects_symlink(tmp_path: Path, relative: str, check: bool) -> None:
    repo = tmp_path / "repo"
    path = _skill(repo) / relative
    outside = tmp_path / "outside"
    path.rename(outside)
    path.symlink_to(outside, target_is_directory=outside.is_dir())
    before = _snapshot(outside) if outside.is_dir() else outside.read_bytes()
    result = generate_repo_skill_evals(repo, check=check)
    assert isinstance(result, Error)
    assert isinstance(result.error, IsolationTamperError)
    assert (_snapshot(outside) if outside.is_dir() else outside.read_bytes()) == before


@pytest.mark.parametrize("source_key", ["split", "task_family", "id", "prompt", "legacy-null"])
def test_later_invalid_suite_aborts_before_writing(tmp_path: Path, source_key: str) -> None:
    _skill(tmp_path)
    skill = _build_source(tmp_path, "text", ("train", "val", "test"))
    skill = skill.rename(skill.with_name("z-demo"))
    path = skill / "evals/evals.json"
    source = json.loads(path.read_text())
    source["skill_name"] = skill.name
    if source_key == "legacy-null":
        del source["contract_version"]
        source["evals"][0]["split"] = None
    else:
        source["evals"][2][source_key] = (
            "../invalid" if source_key in {"id", "split"} else source["evals"][0][source_key]
        )
    path.write_text(json.dumps(source))
    before = _snapshot(tmp_path)
    assert isinstance(generate_repo_skill_evals(tmp_path), Error)
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("key", ["queries", "triggers"])
def test_trigger_only_v2_envelope(tmp_path: Path, key: str) -> None:
    skill = _build_source(tmp_path, "text", ("train", "val", "test"))
    (skill / "evals/evals.json").unlink()
    path = skill / "evals/trigger-evals.json"
    source = {
        "contract_version": "artagon/skill-evals/v2",
        "skill_name": skill.name,
        key: json.loads(path.read_text()),
    }
    path.write_text(json.dumps(source))
    files = _ok(emit_skill_eval_artifacts(skill))
    assert set(files) == {"evals/trigger_tests.yaml", "evals/trigger_tests.holdout.yaml"}


def test_file_and_inline_equivalent_cases_cannot_cross_splits(tmp_path: Path) -> None:
    skill = _skill(tmp_path)
    path = skill / "evals/execution-evals.json"
    source = json.loads(path.read_text())
    filename = "fixtures/sample.txt"
    first, second = source["evals"][:2]
    second["prompt"] = "  " + first["prompt"] + "  "
    second["files"] = [{"path": filename, "content": (path.parent / filename).read_text()}]
    path.write_text(json.dumps(source))
    assert isinstance(emit_skill_eval_artifacts(skill), Error)


def test_atomic_replace_failure_preserves_old_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    skill = _skill(tmp_path)
    before = _snapshot(skill)

    def fail_replace(*args: object, **kwargs: object) -> None:
        raise OSError("injected replace failure")

    with monkeypatch.context() as patch:
        patch.setattr("artagon_eval_skills.generator.filesystem.os.replace", fail_replace)
        assert isinstance(generate_repo_skill_evals(tmp_path), Error)
    assert _snapshot(skill) == before
    assert _ok(generate_repo_skill_evals(tmp_path)).ok
