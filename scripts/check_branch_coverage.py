#!/usr/bin/env python3
"""Enforce pure branch coverage ratio (`covered_branches / num_branches`) from coverage JSON."""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn, cast


class BranchCoverageError(ValueError):
    """Fail-closed branch coverage verification error."""


def _fail(message: str) -> NoReturn:
    raise BranchCoverageError(message)


@dataclass(frozen=True, slots=True)
class BranchSummary:
    covered_branches: int
    num_branches: int
    branch_percent: float
    files_counted: int


class _CliArgs(argparse.Namespace):
    coverage_json: Path
    min_branch_pct: float
    path_prefix: str | None
    max_age_seconds: float | None
    output_format: str


def _parse_int(mapping: dict[str, object], key: str, label: str) -> int:
    raw = mapping.get(key)
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        _fail(f"{label}.{key} must be a non-negative integer, got {raw!r}")
    return raw


def _parse_file_entry(rel_path: str, entry: object) -> tuple[int, int]:
    if not isinstance(entry, dict):
        _fail(f"Malformed file entry for {rel_path}")
    summary = cast(dict[str, object], entry).get("summary")
    if not isinstance(summary, dict):
        _fail(f"Missing summary object for {rel_path}")
    summary_map = cast(dict[str, object], summary)
    covered = _parse_int(summary_map, "covered_branches", rel_path)
    total = _parse_int(summary_map, "num_branches", rel_path)
    if covered > total:
        _fail(f"covered_branches ({covered}) exceeds num_branches ({total}) in {rel_path}")
    return covered, total


def _summarize_prefix(files_map: dict[str, object], prefix: str) -> tuple[int, int, int]:
    norm_prefix = prefix.replace("\\", "/")
    covered = 0
    total = 0
    matched = 0
    for rel_path, entry in files_map.items():
        if not rel_path.replace("\\", "/").startswith(norm_prefix):
            continue
        file_cov, file_tot = _parse_file_entry(rel_path, entry)
        covered += file_cov
        total += file_tot
        matched += 1
    if matched == 0:
        _fail(f"No coverage entries matched path prefix {prefix!r}")
    return covered, total, matched


def _validate_and_summarize_all(data: dict[str, object]) -> tuple[int, int, int, dict[str, object]]:
    totals = data.get("totals")
    if not isinstance(totals, dict):
        _fail("coverage JSON 'totals' must be an object")
    totals_map = cast(dict[str, object], totals)
    covered = _parse_int(totals_map, "covered_branches", "totals")
    total = _parse_int(totals_map, "num_branches", "totals")
    if covered > total:
        _fail(f"covered_branches ({covered}) exceeds num_branches ({total}) in totals")
    files_obj = data.get("files")
    if not isinstance(files_obj, dict) or not files_obj:
        _fail("coverage JSON 'files' must be a non-empty object")
    files_map = cast(dict[str, object], files_obj)
    files_covered, files_total, file_count = _summarize_prefix(files_map, "")
    if files_covered != covered or files_total != total:
        _fail(
            f"coverage JSON totals ({covered}/{total}) disagree with files sum "
            f"({files_covered}/{files_total})"
        )
    return covered, total, file_count, files_map


def _check_freshness(
    coverage_json: Path,
    max_age_seconds: float | None,
    now_epoch: float | None,
) -> None:
    if max_age_seconds is None:
        return
    if not math.isfinite(max_age_seconds) or max_age_seconds < 0.0:
        _fail("--max-age-seconds must be a finite non-negative number")
    now = time.time() if now_epoch is None else now_epoch
    age = now - coverage_json.stat().st_mtime
    if age > max_age_seconds or age < -5.0:
        _fail(f"Coverage JSON is stale (age={age:.1f}s, limit={max_age_seconds:.1f}s)")


def _load_coverage_json(
    coverage_json: Path,
    *,
    max_age_seconds: float | None,
    now_epoch: float | None,
) -> dict[str, object]:
    if coverage_json.is_symlink() or not coverage_json.is_file():
        _fail(f"Coverage JSON is missing or not a regular file: {coverage_json}")
    _check_freshness(coverage_json, max_age_seconds, now_epoch)
    try:
        loaded = cast(object, json.loads(coverage_json.read_text(encoding="utf-8")))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BranchCoverageError(str(exc)) from exc
    if not isinstance(loaded, dict):
        _fail("Coverage JSON root must be an object")
    return cast(dict[str, object], loaded)


def compute_branch_summary(
    coverage_json: Path,
    *,
    path_prefix: str | None = None,
    max_age_seconds: float | None = None,
    now_epoch: float | None = None,
) -> BranchSummary:
    """Load coverage.py JSON (rejecting symlinks/stale/inconsistent reports) and compute pure branch ratio."""
    data = _load_coverage_json(coverage_json, max_age_seconds=max_age_seconds, now_epoch=now_epoch)
    all_covered, all_total, all_matched, files_map = _validate_and_summarize_all(data)
    covered, total, matched = (
        _summarize_prefix(files_map, path_prefix)
        if path_prefix is not None
        else (all_covered, all_total, all_matched)
    )
    if total <= 0:
        _fail("Coverage JSON contains zero measurable branches")
    if covered > total:
        _fail(f"covered_branches ({covered}) exceeds num_branches ({total})")
    pct = (100.0 * covered) / total
    return BranchSummary(
        covered_branches=covered,
        num_branches=total,
        branch_percent=pct,
        files_counted=matched,
    )


def _parse_args(argv: Sequence[str] | None) -> _CliArgs:
    parser = argparse.ArgumentParser(
        description="Check pure branch coverage percentage from a fresh coverage.py JSON report."
    )
    _ = parser.add_argument("--coverage-json", type=Path, required=True)
    _ = parser.add_argument("--min-branch-pct", type=float, default=85.0)
    _ = parser.add_argument("--path-prefix", type=str, default=None)
    _ = parser.add_argument("--max-age-seconds", type=float, default=None)
    _ = parser.add_argument(
        "--format", dest="output_format", choices=("text", "json"), default="text"
    )
    return parser.parse_args(argv, namespace=_CliArgs())


def _emit(ok: bool, summary: BranchSummary | None, min_pct: float, fmt: str, msg: str) -> None:
    if fmt == "json":
        payload: dict[str, object] = {
            "ok": ok,
            "min_branch_pct": min_pct,
            "message": msg,
        }
        if summary is not None:
            payload.update(
                {
                    "covered_branches": summary.covered_branches,
                    "num_branches": summary.num_branches,
                    "branch_percent": round(summary.branch_percent, 4),
                    "files_counted": summary.files_counted,
                }
            )
        _ = sys.stdout.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
        return
    stream = sys.stdout if ok else sys.stderr
    _ = stream.write(f"{msg}\n")


def _validate_threshold(min_branch_pct: float) -> None:
    if not math.isfinite(min_branch_pct) or min_branch_pct <= 0.0 or min_branch_pct > 100.0:
        _fail("--min-branch-pct must be a finite number in (0, 100]")


def main(argv: Sequence[str] | None = None) -> int:
    """Validate pure branch coverage and exit 0 on pass or 2 on failure."""
    cfg = _parse_args(argv)
    try:
        _validate_threshold(cfg.min_branch_pct)
        summary = compute_branch_summary(
            cfg.coverage_json,
            path_prefix=cfg.path_prefix,
            max_age_seconds=cfg.max_age_seconds,
        )
    except BranchCoverageError as exc:
        _emit(False, None, cfg.min_branch_pct, cfg.output_format, f"FAIL branch-coverage: {exc}")
        return 2

    passed = summary.branch_percent >= cfg.min_branch_pct
    status = "OK" if passed else "FAIL"
    msg = (
        f"{status} branch-coverage: {summary.covered_branches}/{summary.num_branches} "
        f"({summary.branch_percent:.2f}% vs floor {cfg.min_branch_pct:.2f}%, "
        f"files={summary.files_counted})"
    )
    _emit(passed, summary, cfg.min_branch_pct, cfg.output_format, msg)
    return 0 if passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
