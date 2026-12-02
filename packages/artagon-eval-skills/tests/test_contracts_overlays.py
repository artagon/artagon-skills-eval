"""Tests for repo overlay resolution: packaged defaults, overlay precedence, fail-closed errors."""

from __future__ import annotations

import json
import tempfile
from importlib.resources import files
from pathlib import Path

import pytest
from expression import NOTHING, Error, Ok, Some
from hypothesis import given, strategies as st

from artagon_eval_core.domain.errors import EvalResult, SchemaUsageError
from artagon_eval_skills.contracts._common import is_json_object
from artagon_eval_skills.contracts._io import decode_json_text
from artagon_eval_skills.contracts.inventory import EXECUTION_RUBRIC_RESOURCE, RUBRIC_RESOURCE
from artagon_eval_skills.contracts.overlays import (
    INVENTORY_RESOURCE,
    SkillRepoOverlays,
    load_skill_repo_overlays,
)

VALID_INVENTORY: dict[str, object] = {
    "schema": "artagon/skill-eval-inventory/v1",
    "contract_version": "artagon/skill-evals/v1",
    "accepted_contract_versions": ["artagon/skill-evals/v1", "artagon/skill-evals/v2"],
    "rubric": "configs/skill_eval_rubric.json",
    "formats": {"evals.json": {"kind": "behavior", "reader": "canonical-v1", "tier": "plan"}},
    "generated_json": ["tasks.skillopt.json"],
    "unsupported_sources": {},
    "unknown_formats": "reject",
    "tiers": {
        "plan": {"supported": True, "evidence": "written response"},
        "execution": {"supported": False, "requires": "bounded tool events"},
    },
    "adapters": {"lanes": {"tier": "plan", "plugins": ["*"]}},
}

_EXTRA_KEYS = st.text(alphabet="abcdefghijklmnopqrstuvwxyz_", min_size=1, max_size=20)
_JSON_SCALARS = st.one_of(st.integers(), st.text(max_size=10), st.booleans(), st.none())


def _packaged_rubric_text() -> str:
    return files("artagon_eval_skills.data").joinpath(RUBRIC_RESOURCE).read_text(encoding="utf-8")


def _packaged_rubric_doc() -> dict[str, object]:
    loaded = _ok_json(decode_json_text(_packaged_rubric_text()))
    if not is_json_object(loaded):
        pytest.fail("packaged plan rubric must be a JSON object")
    return {str(key): value for key, value in loaded.items()}


def _ok_json(result: EvalResult[object]) -> object:
    match result:
        case Ok(value):
            return value
        case Error(err):
            pytest.fail(f"packaged rubric is not JSON: {err.reason_code}")


def _plan_v2_doc() -> dict[str, object]:
    doc = _packaged_rubric_doc()
    doc["version"] = "plan-v2"
    return doc


def _write_overlay(configs: Path, name: str, text: str) -> None:
    configs.mkdir(parents=True, exist_ok=True)
    _ = (configs / name).write_text(text, encoding="utf-8")


def _expect_ok(result: EvalResult[SkillRepoOverlays]) -> SkillRepoOverlays:
    match result:
        case Ok(overlays):
            return overlays
        case Error(err):
            pytest.fail(f"expected Ok, got Error reason_code={err.reason_code}")


def _expect_schema_error(result: EvalResult[SkillRepoOverlays]) -> SchemaUsageError:
    match result:
        case Error(err):
            if not isinstance(err, SchemaUsageError):
                pytest.fail(f"expected SchemaUsageError, got {type(err).__name__}")
            return err
        case Ok(_):
            pytest.fail("expected Error, got Ok")


def _is_not_json(text: str) -> bool:
    return isinstance(decode_json_text(text), Error)


def test_absent_configs_selects_packaged_defaults(tmp_path: Path) -> None:
    overlays = _expect_ok(load_skill_repo_overlays(tmp_path))

    assert overlays.rubric.version == "plan-v1"
    assert overlays.execution_rubric.version == "execution-v1"
    assert overlays.inventory == NOTHING
    assert overlays.provenance[RUBRIC_RESOURCE] == "packaged"
    assert overlays.provenance[EXECUTION_RUBRIC_RESOURCE] == "packaged"
    assert overlays.provenance[INVENTORY_RESOURCE] == "packaged"


def test_valid_inventory_overlay_wins(tmp_path: Path) -> None:
    _write_overlay(tmp_path / "configs", INVENTORY_RESOURCE, json.dumps(VALID_INVENTORY))

    overlays = _expect_ok(load_skill_repo_overlays(tmp_path))

    match overlays.inventory:
        case Some(inventory):
            assert inventory.schema_id == "artagon/skill-eval-inventory/v1"
            assert inventory.contract_version == "artagon/skill-evals/v1"
        case _:
            pytest.fail("expected inventory to be Some")
    assert overlays.provenance[INVENTORY_RESOURCE] == "repo_overlay"
    assert overlays.provenance[RUBRIC_RESOURCE] == "packaged"


def test_valid_rubric_overlay_wins(tmp_path: Path) -> None:
    _write_overlay(tmp_path / "configs", RUBRIC_RESOURCE, json.dumps(_plan_v2_doc()))

    overlays = _expect_ok(load_skill_repo_overlays(tmp_path))

    assert overlays.rubric.version == "plan-v2"
    assert overlays.provenance[RUBRIC_RESOURCE] == "repo_overlay"
    assert overlays.provenance[EXECUTION_RUBRIC_RESOURCE] == "packaged"


def test_explicit_config_dir_is_used(tmp_path: Path) -> None:
    custom = tmp_path / "custom"
    _write_overlay(custom, RUBRIC_RESOURCE, json.dumps(_plan_v2_doc()))

    overlays = _expect_ok(load_skill_repo_overlays(tmp_path, config_dir=custom))

    assert overlays.rubric.version == "plan-v2"
    assert overlays.provenance[RUBRIC_RESOURCE] == "repo_overlay"


def test_explicit_missing_config_dir_is_rejected(tmp_path: Path) -> None:
    err = _expect_schema_error(load_skill_repo_overlays(tmp_path, config_dir=tmp_path / "nope"))

    assert err.reason_code == "overlay_config_dir_missing"
    assert err.exit_code == 2


@pytest.mark.parametrize(
    "name",
    [RUBRIC_RESOURCE, EXECUTION_RUBRIC_RESOURCE, INVENTORY_RESOURCE],
)
def test_malformed_json_overlay_fails_closed(tmp_path: Path, name: str) -> None:
    _write_overlay(tmp_path / "configs", name, "{not json")

    err = _expect_schema_error(load_skill_repo_overlays(tmp_path))

    assert err.exit_code == 2
    assert err.kind == "schema_usage"


def test_duplicate_key_inventory_overlay_fails_closed(tmp_path: Path) -> None:
    # Valid document plus a second "adapters" key: only duplicate detection can reject it.
    text = json.dumps(VALID_INVENTORY)[:-1] + ', "adapters": {}}'
    _write_overlay(tmp_path / "configs", INVENTORY_RESOURCE, text)

    err = _expect_schema_error(load_skill_repo_overlays(tmp_path))

    assert err.exit_code == 2


def test_symlinked_overlay_file_fails_closed(tmp_path: Path) -> None:
    target = tmp_path / "elsewhere" / INVENTORY_RESOURCE
    target.parent.mkdir(parents=True)
    _ = target.write_text(json.dumps(VALID_INVENTORY), encoding="utf-8")
    configs = tmp_path / "configs"
    configs.mkdir()
    (configs / INVENTORY_RESOURCE).symlink_to(target)

    err = _expect_schema_error(load_skill_repo_overlays(tmp_path))

    assert err.exit_code == 2


def test_symlinked_configs_directory_is_rejected(tmp_path: Path) -> None:
    real = tmp_path / "real_configs"
    _write_overlay(real, RUBRIC_RESOURCE, json.dumps(_plan_v2_doc()))
    (tmp_path / "configs").symlink_to(real, target_is_directory=True)

    err = _expect_schema_error(load_skill_repo_overlays(tmp_path))

    assert err.reason_code == "overlay_config_dir_symlink"


def test_inventory_missing_required_field_fails_closed(tmp_path: Path) -> None:
    doc = {key: value for key, value in VALID_INVENTORY.items() if key != "tiers"}
    _write_overlay(tmp_path / "configs", INVENTORY_RESOURCE, json.dumps(doc))

    err = _expect_schema_error(load_skill_repo_overlays(tmp_path))

    assert err.exit_code == 2


@pytest.mark.property
@given(key=_EXTRA_KEYS.filter(lambda k: k not in VALID_INVENTORY), value=_JSON_SCALARS)
def test_inventory_unknown_key_fails_closed(key: str, value: object) -> None:
    doc = {**VALID_INVENTORY, key: value}
    with tempfile.TemporaryDirectory() as tmp:
        _write_overlay(Path(tmp) / "configs", INVENTORY_RESOURCE, json.dumps(doc))

        err = _expect_schema_error(load_skill_repo_overlays(Path(tmp)))

        assert err.exit_code == 2
        assert err.kind == "schema_usage"


@pytest.mark.property
@given(
    key=_EXTRA_KEYS.filter(lambda k: k not in _packaged_rubric_doc()),
    value=_JSON_SCALARS,
)
def test_plan_rubric_unknown_key_fails_closed(key: str, value: object) -> None:
    doc = {**_packaged_rubric_doc(), key: value}
    with tempfile.TemporaryDirectory() as tmp:
        _write_overlay(Path(tmp) / "configs", RUBRIC_RESOURCE, json.dumps(doc))

        err = _expect_schema_error(load_skill_repo_overlays(Path(tmp)))

        assert err.exit_code == 2
        assert err.kind == "schema_usage"


@pytest.mark.property
@given(text=st.text(min_size=1, max_size=50).filter(_is_not_json))
def test_garbage_rubric_overlay_never_falls_back(text: str) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        _write_overlay(Path(tmp) / "configs", RUBRIC_RESOURCE, text)

        result = load_skill_repo_overlays(Path(tmp))

        match result:
            case Error(_):
                pass
            case Ok(_):
                pytest.fail("garbage rubric overlay must never resolve to Ok")
