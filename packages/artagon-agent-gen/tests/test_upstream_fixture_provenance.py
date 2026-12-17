"""Unconditional provenance, holdout-exclusion, and zero-symlink guards for artagon-agent-gen."""

from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path
from typing import Final

TESTS_DIR: Final[Path] = Path(__file__).resolve().parent
PACKAGE_ROOT: Final[Path] = TESTS_DIR.parent
UPSTREAM_FIXTURES_DIR: Final[Path] = TESTS_DIR / "fixtures" / "upstream"
SOURCES_JSON_PATH: Final[Path] = UPSTREAM_FIXTURES_DIR / "SOURCES.json"

#: Unconditional SHA-256 authentication of tests/fixtures/upstream/SOURCES.json (02361f63).
EXPECTED_SOURCES_JSON_SHA256: Final[str] = (
    "94a7706ebea2524bd6e1e5d59add3b90edaacbf5f869dab96ff8b7dc8b6149ba"
)
EXPECTED_ORIGIN_COMMIT: Final[str] = "02361f63286e6022cafbd6ae6eceaa93dfe24286"
EXPECTED_FIXTURE_SETS: Final[frozenset[str]] = frozenset(
    {
        "agent_skill_plugin",
        "cao_plugin",
        "marketplaces",
        "mcp-tool-groups.json",
        "ntm_personas_vectors.json",
        "qmd_plugin",
    }
)


def test_upstream_sources_manifest_matches_pinned_sha256_and_files() -> None:
    assert SOURCES_JSON_PATH.is_file(), f"Missing {SOURCES_JSON_PATH}"
    assert not SOURCES_JSON_PATH.is_symlink()
    raw_bytes = SOURCES_JSON_PATH.read_bytes()
    actual_sha = hashlib.sha256(raw_bytes).hexdigest()
    assert actual_sha == EXPECTED_SOURCES_JSON_SHA256, (
        f"SOURCES.json digest drifted: {actual_sha} != {EXPECTED_SOURCES_JSON_SHA256}"
    )
    manifest = json.loads(raw_bytes.decode("utf-8"))
    assert manifest["schema_version"] == "upstream-fixture-sources/v1"
    assert manifest["origin_commit"] == EXPECTED_ORIGIN_COMMIT
    assert len(manifest["excluded_holdouts"]) == 6

    expected_map: dict[str, str] = {}
    for entry in manifest["files"]:
        rel = str(entry["fixture_path"])
        assert rel not in expected_map, f"Duplicate entry in SOURCES.json: {rel}"
        expected_map[rel] = str(entry["sha256"])

    on_disk: set[str] = set()
    for dirpath, dirnames, filenames in os.walk(UPSTREAM_FIXTURES_DIR, followlinks=False):
        dirnames[:] = [d for d in dirnames if d not in {"__pycache__", ".pytest_cache"}]
        base = Path(dirpath)
        for name in filenames:
            full = base / name
            rel = full.relative_to(UPSTREAM_FIXTURES_DIR).as_posix()
            if rel == "SOURCES.json":
                continue
            on_disk.add(rel)
            assert ".holdout." not in f".{name.lower()}.", f"Holdout leaked: {rel}"
            assert rel in expected_map, f"Untracked file in fixtures/upstream: {rel}"
            file_sha = hashlib.sha256(full.read_bytes()).hexdigest()
            assert file_sha == expected_map[rel], f"Fixture digest mismatch: {rel}"
        for dname in dirnames:
            assert ".holdout." not in f".{dname.lower()}.", f"Holdout dir leaked: {dname}"

    assert on_disk == set(expected_map), (
        f"Mismatch between SOURCES.json and fixtures/upstream: "
        f"missing={sorted(set(expected_map) - on_disk)}, extra={sorted(on_disk - set(expected_map))}"
    )
    top_level = {p.name for p in UPSTREAM_FIXTURES_DIR.iterdir() if p.name != "SOURCES.json"}
    assert top_level == EXPECTED_FIXTURE_SETS


def test_zero_symlinks_exist_anywhere_under_artagon_agent_gen_package() -> None:
    symlinks: list[str] = []
    for dirpath, dirnames, filenames in os.walk(PACKAGE_ROOT, followlinks=False):
        base = Path(dirpath)
        # Skip transient Python bytecode caches if present
        dirnames[:] = [d for d in dirnames if d not in {"__pycache__", ".pytest_cache"}]
        for name in (*dirnames, *filenames):
            full = base / name
            st = os.lstat(full)
            if stat.S_ISLNK(st.st_mode):
                symlinks.append(full.relative_to(PACKAGE_ROOT).as_posix())
    assert symlinks == [], f"Forbidden symlinks found under {PACKAGE_ROOT}: {symlinks}"
