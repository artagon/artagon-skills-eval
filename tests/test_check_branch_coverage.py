"""Unit tests for scripts/check_branch_coverage.py pure branch coverage enforcement."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol, cast

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


class _BranchCovMod(Protocol):
    def main(self, argv: Sequence[str] | None = None) -> int: ...


def _load_mod() -> _BranchCovMod:
    script = REPO_ROOT / "scripts" / "check_branch_coverage.py"
    spec = importlib.util.spec_from_file_location("check_branch_coverage_mod", script)
    assert spec is not None
    assert spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return cast(_BranchCovMod, mod)


def _write_report(
    path: Path,
    *,
    covered: int,
    total: int,
    combined_pct: float = 93.0,
    files: dict[str, dict[str, object]] | None = None,
) -> Path:
    payload: dict[str, object] = {
        "totals": {
            "covered_branches": covered,
            "num_branches": total,
            "percent_covered": combined_pct,
        },
        "files": (
            files
            if files is not None
            else {
                "packages/artagon-agent-gen/src/artagon_agent_gen/a.py": {
                    "summary": {"covered_branches": covered, "num_branches": total}
                }
            }
        ),
    }
    _ = path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_pure_branch_ratio_fails_even_when_combined_coverage_is_high(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    mod = _load_mod()
    report = _write_report(tmp_path / "cov.json", covered=849, total=1000, combined_pct=95.5)
    rc = mod.main(["--coverage-json", str(report), "--min-branch-pct", "85", "--format", "json"])
    assert rc == 2
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False
    assert out["branch_percent"] == pytest.approx(84.9)


def test_pure_branch_ratio_passes_at_and_above_threshold(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    mod = _load_mod()
    report = _write_report(tmp_path / "cov.json", covered=850, total=1000)
    rc = mod.main(["--coverage-json", str(report), "--min-branch-pct", "85", "--format", "json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["branch_percent"] == pytest.approx(85.0)


def test_path_prefix_filtering_isolates_target_package(tmp_path: Path) -> None:
    mod = _load_mod()
    files: dict[str, dict[str, object]] = {
        "packages/artagon-agent-gen/src/artagon_agent_gen/a.py": {
            "summary": {"covered_branches": 80, "num_branches": 100}
        },
        "packages/artagon-eval-core/src/artagon_eval_core/b.py": {
            "summary": {"covered_branches": 990, "num_branches": 1000}
        },
    }
    report = _write_report(tmp_path / "cov.json", covered=1070, total=1100, files=files)
    # Whole totals pass (97.3%), but scoped to agent-gen fails (80.0% < 85.0%).
    assert mod.main(["--coverage-json", str(report), "--min-branch-pct", "85"]) == 0
    assert (
        mod.main(
            [
                "--coverage-json",
                str(report),
                "--min-branch-pct",
                "85",
                "--path-prefix",
                "packages/artagon-agent-gen/src/",
            ]
        )
        == 2
    )


def test_fails_closed_on_missing_symlink_malformed_zero_and_stale_reports(tmp_path: Path) -> None:
    mod = _load_mod()
    assert mod.main(["--coverage-json", str(tmp_path / "missing.json")]) == 2

    bad = tmp_path / "bad.json"
    _ = bad.write_text("{not-json", encoding="utf-8")
    assert mod.main(["--coverage-json", str(bad)]) == 2

    zero = _write_report(tmp_path / "zero.json", covered=0, total=0)
    assert mod.main(["--coverage-json", str(zero)]) == 2

    # QA-07: Empty `files` with positive totals and disagreeing totals must fail closed.
    empty_files = _write_report(tmp_path / "empty_files.json", covered=10, total=10, files={})
    assert mod.main(["--coverage-json", str(empty_files)]) == 2

    mismatch = _write_report(
        tmp_path / "mismatch.json",
        covered=100,
        total=100,
        files={
            "packages/artagon-agent-gen/src/a.py": {
                "summary": {"covered_branches": 90, "num_branches": 100}
            }
        },
    )
    assert mod.main(["--coverage-json", str(mismatch)]) == 2
    # SOL-13 / D2-04: Scoped --path-prefix MUST ALSO reject contradictory totals and per-file covered > total!
    assert (
        mod.main(
            [
                "--coverage-json",
                str(mismatch),
                "--path-prefix",
                "packages/artagon-agent-gen/src/",
                "--min-branch-pct",
                "85",
            ]
        )
        == 2
    )
    impossible_per_file = _write_report(
        tmp_path / "impossible.json",
        covered=85,
        total=100,
        files={
            "packages/artagon-agent-gen/src/a.py": {
                "summary": {"covered_branches": 85, "num_branches": 50}
            },
            "packages/artagon-agent-gen/src/b.py": {
                "summary": {"covered_branches": 0, "num_branches": 50}
            },
        },
    )
    assert (
        mod.main(
            [
                "--coverage-json",
                str(impossible_per_file),
                "--path-prefix",
                "packages/artagon-agent-gen/src/",
                "--min-branch-pct",
                "85",
            ]
        )
        == 2
    )

    valid = _write_report(tmp_path / "valid.json", covered=90, total=100)
    assert mod.main(["--coverage-json", str(valid), "--max-age-seconds", "inf"]) == 2
    assert mod.main(["--coverage-json", str(valid), "--max-age-seconds", "nan"]) == 2
    assert mod.main(["--coverage-json", str(valid), "--min-branch-pct", "nan"]) == 2

    real = _write_report(tmp_path / "real.json", covered=90, total=100)
    link = tmp_path / "link.json"
    link.symlink_to(real)
    assert mod.main(["--coverage-json", str(link)]) == 2

    old_epoch = time.time() - 600.0
    os.utime(real, (old_epoch, old_epoch))
    assert mod.main(["--coverage-json", str(real), "--max-age-seconds", "30"]) == 2
