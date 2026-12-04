"""Offline tests for the SkillSpec tool-pin manifest, repo pin loading, and drift checks."""

from __future__ import annotations

import json
import re
from importlib import resources
from typing import TYPE_CHECKING, Final, Never

import pytest
from expression import Error, Ok
from hypothesis import given, strategies as st
from pydantic import ValidationError

from artagon_eval_core.domain.errors import EvalError, EvalResult
from artagon_eval_skillspec import pin_manifest
from artagon_eval_skillspec.pin_manifest import (
    HARD_REFUSED_SUBCOMMANDS,
    MAX_PIN_BYTES,
    READ_ONLY_SUBCOMMANDS,
    ToolPinManifest,
    enforce_no_pin_drift,
    load_packaged_pin,
    load_repo_pin,
    parse_pin_manifest,
    resolve_pin,
)

if TYPE_CHECKING:
    from conftest import Support

CANONICAL_ALLOWED: Final = ("doctor", "boundary assess", "boundary check", "index", "route")
CANONICAL_REFUSED: Final = (
    "install",
    "pull",
    "update",
    "hook",
    "router",
    "boundary guard",
    "visibility",
)
CANONICAL_KEYS: Final = (
    "schema",
    "tool",
    "crate",
    "version",
    "license",
    "install_method",
    "forbid_piped_install_scripts",
    "version_flag",
    "version_regex",
    "allowed_subcommands",
    "refused_subcommands",
    "artifacts",
)
DARWIN_KEY: Final = "darwin-arm64"
DARWIN_DIGEST: Final = "a71057952c335e690ae01ff934a63566cbd6768a66aa29c8ea3648c9bb01582a"
HEX_ALPHABET: Final = "0123456789abcdef"


def _ok[T](result: EvalResult[T]) -> T:
    assert isinstance(result, Ok), f"expected Ok, got {result!r}"
    return result.ok


def _err[T](result: EvalResult[T]) -> EvalError:
    assert isinstance(result, Error), f"expected Error, got {result!r}"
    return result.error


def _assert_usage_reason[T](result: EvalResult[T], reason: str) -> None:
    error = _err(result)
    assert error.kind == "schema_usage"
    assert error.reason_code == reason
    assert error.exit_code == 2


def _assert_drift[T](result: EvalResult[T]) -> None:
    error = _err(result)
    assert error.kind == "isolation_tamper"
    assert error.reason_code == "skillspec_pin_drift"
    assert error.exit_code == 5


def _artifacts_text(support: Support, artifacts: dict[str, str]) -> str:
    doc = support.canonical_pin()
    doc["artifacts"] = artifacts
    return json.dumps(doc)


def _valid_doc(version: str, allowed: list[str], platforms: dict[str, str]) -> dict[str, object]:
    return {
        "schema": "artagon/tool-pin/v1",
        "tool": "skillspec",
        "crate": "skillspec",
        "version": version,
        "license": "MIT OR Apache-2.0",
        "install_method": "cargo_install_locked_verified_artifact_map",
        "forbid_piped_install_scripts": True,
        "version_flag": "--version",
        "version_regex": f"^skillspec\\s+{re.escape(version)}(?:\\s|$)",
        "allowed_subcommands": list(allowed),
        "refused_subcommands": sorted(HARD_REFUSED_SUBCOMMANDS),
        "artifacts": dict(platforms),
    }


_SEMVER = st.builds(
    lambda a, b, c: f"{a}.{b}.{c}",
    st.integers(0, 99),
    st.integers(0, 99),
    st.integers(0, 99),
)
_DIGEST = st.text(alphabet=HEX_ALPHABET, min_size=64, max_size=64)
_PLATFORM = st.sampled_from(("darwin-arm64", "linux-x86_64", "linux-aarch64", "windows-x86_64"))


# A. Packaged pin content ----------------------------------------------------


def test_packaged_pin_fields_match_canonical_values() -> None:
    manifest = _ok(load_packaged_pin())
    assert manifest.schema_id == "artagon/tool-pin/v1"
    assert manifest.tool == "skillspec"
    assert manifest.crate == "skillspec"
    assert manifest.version == "0.2.2"
    assert manifest.license == "MIT OR Apache-2.0"
    assert manifest.forbid_piped_install_scripts is True
    assert manifest.version_flag == "--version"
    assert manifest.allowed_subcommands == CANONICAL_ALLOWED
    assert manifest.refused_subcommands == CANONICAL_REFUSED
    assert dict(manifest.artifacts.items()) == {DARWIN_KEY: DARWIN_DIGEST}


def test_packaged_json_file_equals_canonical_document(support: Support) -> None:
    text = (
        resources.files("artagon_eval_skillspec")
        .joinpath("skillspec_pin.json")
        .read_text(encoding="utf-8")
    )
    assert json.loads(text) == support.canonical_pin()


# B. Lazy loading -------------------------------------------------------------


def test_load_packaged_pin_reports_unreadable_resource(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fail(*_args: object, **_kwargs: object) -> Never:
        raise OSError("simulated resource read failure")

    monkeypatch.setattr(pin_manifest.resources, "files", _fail)
    _assert_usage_reason(load_packaged_pin(), "skillspec_pin_unreadable")


# C. Parsing and round trip --------------------------------------------------


def test_parse_accepts_canonical_pin_text(support: Support) -> None:
    manifest = _ok(parse_pin_manifest(support.pin_text()))
    assert manifest.version == "0.2.2"


@pytest.mark.property
@given(
    version=_SEMVER,
    allowed=st.lists(st.sampled_from(sorted(READ_ONLY_SUBCOMMANDS)), min_size=1, unique=True),
    platforms=st.dictionaries(_PLATFORM, _DIGEST, min_size=1),
)
def test_round_trip_law_for_generated_valid_pins(
    version: str, allowed: list[str], platforms: dict[str, str]
) -> None:
    doc = _valid_doc(version, allowed, platforms)
    manifest = _ok(parse_pin_manifest(json.dumps(doc)))
    again = _ok(parse_pin_manifest(manifest.model_dump_json(by_alias=True)))
    assert again == manifest


# D. Strict rejection --------------------------------------------------------


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("schema", "artagon/tool-pin/v2"),
        ("tool", "other-tool"),
        ("crate", "other-crate"),
        ("forbid_piped_install_scripts", False),
        ("forbid_piped_install_scripts", "true"),
        ("version_flag", "-V"),
        ("version", "0.2"),
        ("allowed_subcommands", []),
        ("refused_subcommands", []),
        ("version_regex", "^("),
        ("version_regex", "skillspec\\s+0\\.2\\.2"),
        ("version_regex", "^skillspec\\s+9\\.9\\.9$"),
    ],
)
def test_invalid_field_value_is_rejected(support: Support, field: str, value: object) -> None:
    result = parse_pin_manifest(support.pin_text(**{field: value}))
    _assert_usage_reason(result, "invalid_skillspec_pin")


def test_extra_unknown_key_is_rejected(support: Support) -> None:
    doc = support.pin_document()
    doc["unexpected"] = "value"
    _assert_usage_reason(parse_pin_manifest(json.dumps(doc)), "invalid_skillspec_pin")


def test_duplicate_allowed_entry_is_rejected(support: Support) -> None:
    doc = support.pin_document()
    doc["allowed_subcommands"] = ["doctor", "doctor"]
    _assert_usage_reason(parse_pin_manifest(json.dumps(doc)), "invalid_skillspec_pin")


def test_duplicate_refused_entry_is_rejected(support: Support) -> None:
    doc = support.pin_document()
    doc["refused_subcommands"] = [*CANONICAL_REFUSED, "install"]
    _assert_usage_reason(parse_pin_manifest(json.dumps(doc)), "invalid_skillspec_pin")


@pytest.mark.parametrize("entry", ["install", "compile"])
def test_unknown_or_mutating_allowlist_entry_is_rejected(support: Support, entry: str) -> None:
    doc = support.pin_document()
    doc["allowed_subcommands"] = [*CANONICAL_ALLOWED, entry]
    _assert_usage_reason(parse_pin_manifest(json.dumps(doc)), "invalid_skillspec_pin")


@pytest.mark.parametrize("missing", sorted(HARD_REFUSED_SUBCOMMANDS))
def test_refusal_list_missing_hard_refusal_is_rejected(support: Support, missing: str) -> None:
    doc = support.pin_document()
    doc["refused_subcommands"] = [e for e in CANONICAL_REFUSED if e != missing]
    _assert_usage_reason(parse_pin_manifest(json.dumps(doc)), "invalid_skillspec_pin")


def test_entry_in_both_lists_is_rejected(support: Support) -> None:
    doc = support.pin_document()
    doc["refused_subcommands"] = [*CANONICAL_REFUSED, "doctor"]
    _assert_usage_reason(parse_pin_manifest(json.dumps(doc)), "invalid_skillspec_pin")


@pytest.mark.parametrize("digest", ["A" * 64, "a" * 63, "a" * 65, "g" * 64, ""])
def test_non_lowercase_hex_digest_is_rejected(support: Support, digest: str) -> None:
    result = parse_pin_manifest(_artifacts_text(support, {DARWIN_KEY: digest}))
    _assert_usage_reason(result, "invalid_skillspec_pin")


@pytest.mark.parametrize("platform_key", ["Darwin-arm64", "darwin arm64", "darwin-ARM64"])
def test_invalid_platform_key_is_rejected(support: Support, platform_key: str) -> None:
    result = parse_pin_manifest(_artifacts_text(support, {platform_key: DARWIN_DIGEST}))
    _assert_usage_reason(result, "invalid_skillspec_pin")


def test_missing_field_list_matches_canonical_keys(support: Support) -> None:
    assert set(CANONICAL_KEYS) == set(support.canonical_pin())


@pytest.mark.parametrize("key", CANONICAL_KEYS)
def test_missing_required_field_is_rejected(support: Support, key: str) -> None:
    doc = support.pin_document()
    del doc[key]
    _assert_usage_reason(parse_pin_manifest(json.dumps(doc)), "invalid_skillspec_pin")


# E. Property tests ----------------------------------------------------------


@pytest.mark.property
@given(text=st.text())
def test_parse_never_raises_on_arbitrary_text(text: str) -> None:
    result = parse_pin_manifest(text)
    if isinstance(result, Error):
        assert result.error.kind == "schema_usage"
    else:
        assert isinstance(result, Ok)


@pytest.mark.property
@given(digest=st.text().filter(lambda s: re.fullmatch(r"[0-9a-f]{64}", s) is None))
def test_any_non_64_hex_digest_fails_parsing(support: Support, digest: str) -> None:
    doc = support.pin_document()
    doc["artifacts"] = {DARWIN_KEY: digest}
    _assert_usage_reason(parse_pin_manifest(json.dumps(doc)), "invalid_skillspec_pin")


@pytest.mark.property
@given(entry=st.text(min_size=1).filter(lambda s: s.strip() not in READ_ONLY_SUBCOMMANDS))
def test_any_non_readonly_allowlist_entry_fails_parsing(support: Support, entry: str) -> None:
    doc = support.pin_document()
    doc["allowed_subcommands"] = [*CANONICAL_ALLOWED, entry]
    _assert_usage_reason(parse_pin_manifest(json.dumps(doc)), "invalid_skillspec_pin")


@pytest.mark.property
@given(removed=st.sets(st.sampled_from(sorted(HARD_REFUSED_SUBCOMMANDS)), min_size=1))
def test_any_dropped_hard_refusal_fails_parsing(support: Support, removed: set[str]) -> None:
    doc = support.pin_document()
    doc["refused_subcommands"] = [e for e in CANONICAL_REFUSED if e not in removed]
    _assert_usage_reason(parse_pin_manifest(json.dumps(doc)), "invalid_skillspec_pin")


def test_error_messages_never_echo_input(support: Support) -> None:
    marker = "marker-7f3a9c-do-not-echo"
    doc = support.pin_document()
    doc["tool"] = marker
    doc[marker] = "value"
    error = _err(parse_pin_manifest(json.dumps(doc)))
    assert marker not in str(error.message)
    assert marker not in error.model_dump_json()
    assert marker not in error.reason_code


def test_canonical_lists_match_policy_constants() -> None:
    assert frozenset(CANONICAL_ALLOWED) == READ_ONLY_SUBCOMMANDS
    assert frozenset(CANONICAL_REFUSED) == HARD_REFUSED_SUBCOMMANDS


# F. Immutability ------------------------------------------------------------


def test_parsed_manifest_rejects_field_assignment(support: Support) -> None:
    manifest: ToolPinManifest = _ok(parse_pin_manifest(support.pin_text()))
    with pytest.raises(ValidationError):
        manifest.version = "9.9.9"


# G. Repo pin loading --------------------------------------------------------


def test_load_repo_pin_accepts_installed_pin(support: Support) -> None:
    bundle, _ = support.ports()
    support.install_pin(bundle)
    manifest = _ok(load_repo_pin(bundle.fs, support.repo_root, support.pin_rel))
    assert manifest.version == "0.2.2"


def test_load_repo_pin_missing_file_is_unreadable(support: Support) -> None:
    bundle, _ = support.ports()
    result = load_repo_pin(bundle.fs, support.repo_root, support.pin_rel)
    _assert_usage_reason(result, "skillspec_pin_unreadable")


def test_load_repo_pin_symlinked_file_is_unreadable(support: Support) -> None:
    bundle, _ = support.ports()
    support.install_pin(bundle)
    bundle.fs.symlinks.add(support.repo_root / support.pin_rel)
    result = load_repo_pin(bundle.fs, support.repo_root, support.pin_rel)
    _assert_usage_reason(result, "skillspec_pin_unreadable")


def test_load_repo_pin_symlinked_parent_is_unreadable(support: Support) -> None:
    bundle, _ = support.ports()
    support.install_pin(bundle)
    bundle.fs.symlinks.add(support.repo_root / "configs")
    result = load_repo_pin(bundle.fs, support.repo_root, support.pin_rel)
    _assert_usage_reason(result, "skillspec_pin_unreadable")


@pytest.mark.parametrize("rel_path", ["../outside.json", "/etc/passwd"])
def test_load_repo_pin_rejects_traversal_and_absolute_paths(
    support: Support, rel_path: str
) -> None:
    bundle, _ = support.ports()
    support.install_pin(bundle)
    result = load_repo_pin(bundle.fs, support.repo_root, rel_path)
    _assert_usage_reason(result, "skillspec_pin_unreadable")


def test_load_repo_pin_rejects_oversized_file(support: Support) -> None:
    bundle, _ = support.ports()
    bundle.fs.files[support.repo_root / support.pin_rel] = b" " * (MAX_PIN_BYTES + 1)
    result = load_repo_pin(bundle.fs, support.repo_root, support.pin_rel)
    _assert_usage_reason(result, "skillspec_pin_unreadable")


def test_load_repo_pin_rejects_invalid_utf8(support: Support) -> None:
    bundle, _ = support.ports()
    bundle.fs.files[support.repo_root / support.pin_rel] = b"\xff\xfe"
    result = load_repo_pin(bundle.fs, support.repo_root, support.pin_rel)
    _assert_usage_reason(result, "skillspec_pin_unreadable")


def test_load_repo_pin_rejects_malformed_json(support: Support) -> None:
    bundle, _ = support.ports()
    support.install_pin(bundle, text="{not valid json")
    result = load_repo_pin(bundle.fs, support.repo_root, support.pin_rel)
    _assert_usage_reason(result, "invalid_skillspec_pin")


# H. Drift enforcement -------------------------------------------------------


def test_drift_check_accepts_identical_pins() -> None:
    trusted = _ok(load_packaged_pin())
    assert _ok(enforce_no_pin_drift(trusted, trusted)) == trusted


def test_drift_check_accepts_added_platform(support: Support) -> None:
    trusted = _ok(load_packaged_pin())
    candidate = _ok(parse_pin_manifest(support.pin_text()))
    assert candidate.artifacts.get(support.platform) is not None
    assert _ok(enforce_no_pin_drift(trusted, candidate)) == candidate


def test_drift_check_rejects_changed_darwin_digest(support: Support) -> None:
    trusted = _ok(load_packaged_pin())
    candidate = _ok(parse_pin_manifest(_artifacts_text(support, {DARWIN_KEY: "0" * 64})))
    _assert_drift(enforce_no_pin_drift(trusted, candidate))


def test_drift_check_rejects_consistent_version_and_regex_change(support: Support) -> None:
    trusted = _ok(load_packaged_pin())
    doc = support.canonical_pin()
    doc["version"] = "0.2.3"
    doc["version_regex"] = "^skillspec\\s+0\\.2\\.3(?:\\s|$)"
    candidate = _ok(parse_pin_manifest(json.dumps(doc)))
    _assert_drift(enforce_no_pin_drift(trusted, candidate))


def test_drift_check_rejects_regex_only_change(support: Support) -> None:
    trusted = _ok(load_packaged_pin())
    doc = support.canonical_pin()
    doc["version_regex"] = "^skillspec\\s+0\\.2\\.2\\b"
    candidate = _ok(parse_pin_manifest(json.dumps(doc)))
    _assert_drift(enforce_no_pin_drift(trusted, candidate))


@pytest.mark.property
@given(digest=_DIGEST.filter(lambda d: d != DARWIN_DIGEST))
def test_any_changed_darwin_digest_is_detected_as_drift(support: Support, digest: str) -> None:
    trusted = _ok(load_packaged_pin())
    candidate = _ok(parse_pin_manifest(_artifacts_text(support, {DARWIN_KEY: digest})))
    _assert_drift(enforce_no_pin_drift(trusted, candidate))


# I. resolve_pin -------------------------------------------------------------


def test_resolve_pin_accepts_installed_pin(support: Support) -> None:
    bundle, _ = support.ports()
    support.install_pin(bundle)
    manifest = _ok(resolve_pin(bundle.fs, support.repo_root, support.pin_rel))
    assert manifest.version == "0.2.2"


def test_resolve_pin_rejects_changed_darwin_digest(support: Support) -> None:
    bundle, _ = support.ports()
    support.install_pin(bundle, text=_artifacts_text(support, {DARWIN_KEY: "0" * 64}))
    _assert_drift(resolve_pin(bundle.fs, support.repo_root, support.pin_rel))


def test_resolve_pin_rejects_malformed_pin(support: Support) -> None:
    bundle, _ = support.ports()
    support.install_pin(bundle, text="{not valid json")
    _assert_usage_reason(
        resolve_pin(bundle.fs, support.repo_root, support.pin_rel), "invalid_skillspec_pin"
    )


def test_resolve_pin_reports_missing_repo_pin(support: Support) -> None:
    bundle, _ = support.ports()
    _assert_usage_reason(
        resolve_pin(bundle.fs, support.repo_root, support.pin_rel), "skillspec_pin_unreadable"
    )
