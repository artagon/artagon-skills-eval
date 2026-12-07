"""Fixture byte parity, packaged pin loading, binary verification, and lazy pin I/O."""

from __future__ import annotations

import hashlib
import json
import platform
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Final

import pytest
from expression import Error, Ok

from artagon_eval_core.domain.errors import (
    AdapterUnavailableError,
    IsolationTamperError,
    SchemaUsageError,
)
from artagon_eval_waza.pin import (
    WAZA_PINNED_VERSION,
    load_waza_pin,
    parse_waza_pin,
    verify_waza_binary,
)
from artagon_eval_waza.plugin import host_platform_key

if TYPE_CHECKING:
    from conftest import WazaEnv

FIXTURE_DIR: Final[Path] = Path(__file__).parent / "fixtures" / "waza"
# SHA-256 of the upstream artagon-scripts fixtures (byte-for-byte copies).
EXPECTED_FIXTURE_SHA256: Final[dict[str, str]] = {
    "PROVENANCE.json": "d4eed96dfb1181ab2d35c1bd547dbaa4a93146282025192a6af72db22bf29c04",
    "sample_eval.yaml": "0c3ae56b6ca39f8ef9446375cb152c2943a815972c5a86fbebf71e49b540c47a",
    "sample_outcome.json": "f44a5e4acb15713e739550317be5c8dc20a59b6b710cd1b751cce50073483f9e",
    "tasks/task-01.yaml": "c3508d5d142300ed7aa476ceccc54a3fcf995e4d3d32220e5149239407344380",
}
PIN_SHA256: Final[str] = "dbe7b2b73fc3509d02027d762603106c188de88b79d6758a0abf38b13f2184e2"
EXPECTED_PIN_ARTIFACTS: Final[dict[str, str]] = {
    "darwin-arm64": "8ea238f6d539c23a6116cd59710075f341ffb305c5674c34cb4e7998d3459abd",
    "darwin-x86_64": "5f08f8488dce72576a652203d9cad2ed8e19b49c62b08c98e544690d2190f921",
    "linux-arm64": "a6437f4687d70f3b3fd438639d4b3c754dc478e692767abd3a67baa8734f0487",
    "linux-x86_64": "9c7397d8d28127d7c99ec6ad1fab730cbd438174a3960afbc82c3a60dacccb74",
    "win32-arm64": "5a26c9da90a32cf9c0600dc6ad66859e3fd8f4f6420f26b35cd0edc5e19b2f99",
    "win32-x86_64": "1c4e61f53e2db782f403f1ef566ab4f112282c71ddc3640d3ffe8cba503d02f4",
}
PACKAGE_DIR: Final[Path] = Path(__file__).parents[1] / "src" / "artagon_eval_waza"


@pytest.mark.parametrize(("rel", "digest"), sorted(EXPECTED_FIXTURE_SHA256.items()))
def test_fixture_bytes_match_upstream(rel: str, digest: str) -> None:
    assert hashlib.sha256((FIXTURE_DIR / rel).read_bytes()).hexdigest() == digest


def test_provenance_lists_every_copied_fixture() -> None:
    provenance = json.loads((FIXTURE_DIR / "PROVENANCE.json").read_text(encoding="utf-8"))
    assert provenance["commit_sha"] == "d537bf00d4d442a1935ceba2fbc664b9ccb497b2"
    assert sorted(provenance["files"]) == sorted(
        k for k in EXPECTED_FIXTURE_SHA256 if k != "PROVENANCE.json"
    )


def test_packaged_pin_is_byte_identical_and_strict() -> None:
    assert hashlib.sha256((PACKAGE_DIR / "waza_pin.json").read_bytes()).hexdigest() == PIN_SHA256
    pin = load_waza_pin()
    assert isinstance(pin, Ok)
    assert pin.ok.version == WAZA_PINNED_VERSION
    assert pin.ok.tag == "v0.41.0"
    assert pin.ok.commit == "d537bf00d4d442a1935ceba2fbc664b9ccb497b2"
    assert pin.ok.outcome_schema_version == "1.0"
    assert pin.ok.sha256_verification == "required_artifact_map"
    assert len(pin.ok.artifacts) == 6
    assert dict(pin.ok.artifacts.items()) == EXPECTED_PIN_ARTIFACTS


@pytest.mark.parametrize(
    ("plat", "machine", "expected"),
    [
        ("darwin", "arm64", "darwin-arm64"),
        ("darwin", "x86_64", "darwin-x86_64"),
        ("linux", "aarch64", "linux-arm64"),
        ("linux", "x86_64", "linux-x86_64"),
        ("win32", "AMD64", "win32-x86_64"),
        ("win32", "ARM64", "win32-arm64"),
    ],
)
def test_host_platform_key_normalizes_machine_aliases(
    monkeypatch: pytest.MonkeyPatch, plat: str, machine: str, expected: str
) -> None:
    monkeypatch.setattr(sys, "platform", plat)
    monkeypatch.setattr(platform, "machine", lambda: machine)
    key = host_platform_key()
    assert key == expected
    pin = load_waza_pin()
    assert isinstance(pin, Ok)
    assert key in pin.ok.artifacts


@pytest.mark.parametrize(
    "mutation",
    [
        {"version": "0.40.0"},
        {"tool": "other"},
        {"commit": "abc"},
        {"unexpected": True},
        {"sha256_verification": "none"},
    ],
)
def test_pin_rejects_drift(mutation: dict[str, object]) -> None:
    doc = json.loads((PACKAGE_DIR / "waza_pin.json").read_text(encoding="utf-8")) | mutation
    result = parse_waza_pin(json.dumps(doc))
    assert isinstance(result, Error)
    assert isinstance(result.error, SchemaUsageError)
    assert result.error.reason_code == "invalid_waza_pin"


_IMPORT_PROBE: Final[str] = """
import sys
opened = []
def hook(event, args):
    if event == "open" and args and isinstance(args[0], str) and args[0].endswith("waza_pin.json"):
        opened.append(args[0])
sys.addaudithook(hook)
import artagon_eval_waza, artagon_eval_waza.plugin, artagon_eval_waza.compiler
import artagon_eval_waza.exporter, artagon_eval_waza.runner, artagon_eval_waza.pin
before = len(opened)
artagon_eval_waza.pin.load_waza_pin()
print(before, len(opened))
"""


def test_import_performs_zero_pin_disk_reads() -> None:
    proc = subprocess.run(
        [sys.executable, "-c", _IMPORT_PROBE], capture_output=True, text=True, check=False
    )
    assert proc.returncode == 0, proc.stderr
    before, after = (int(token) for token in proc.stdout.split())
    assert before == 0
    assert after >= 1


def test_verify_binary_accepts_pinned_digest_and_version(empty_env: WazaEnv) -> None:
    empty_env.install_binary()
    result = verify_waza_binary(
        empty_env.ports.fs,
        empty_env.ports.subprocess,
        empty_env.pin(),
        path_env=empty_env.SAFE_PATH,
        platform_key=empty_env.PLATFORM,
    )
    assert isinstance(result, Ok)
    assert result.ok.binary != empty_env.BINARY
    assert result.ok.binary.name == empty_env.BINARY.name
    probe = empty_env.ports.subprocess.requests[0]
    assert probe.argv == (str(empty_env.BINARY), "--version")
    assert dict(probe.env.items())["PATH"] == "/usr/bin:/bin"


def test_verify_binary_detects_digest_tamper_before_executing(empty_env: WazaEnv) -> None:
    empty_env.install_binary()
    result = verify_waza_binary(
        empty_env.ports.fs,
        empty_env.ports.subprocess,
        empty_env.pin("0" * 64),
        path_env=empty_env.SAFE_PATH,
        platform_key=empty_env.PLATFORM,
    )
    assert isinstance(result, Error)
    assert isinstance(result.error, IsolationTamperError)
    assert result.error.reason_code == "pin_sha256_mismatch"
    assert empty_env.ports.subprocess.requests == []


def test_verify_binary_rejects_version_mismatch(empty_env: WazaEnv) -> None:
    empty_env.install_binary("waza version 0.42.0\n")
    result = verify_waza_binary(
        empty_env.ports.fs,
        empty_env.ports.subprocess,
        empty_env.pin(),
        path_env=empty_env.SAFE_PATH,
        platform_key=empty_env.PLATFORM,
    )
    assert isinstance(result, Error)
    assert result.error.reason_code == "dependency_version_mismatch"
    assert int(result.error.exit_code) == 5


def test_verify_binary_requires_platform_artifact(empty_env: WazaEnv) -> None:
    empty_env.install_binary()
    result = verify_waza_binary(
        empty_env.ports.fs,
        empty_env.ports.subprocess,
        empty_env.pin(),
        path_env=empty_env.SAFE_PATH,
        platform_key="other-plat",
    )
    assert isinstance(result, Error)
    assert result.error.reason_code == "waza_pin_artifact_missing"


def test_verify_binary_missing_is_adapter_unavailable(empty_env: WazaEnv) -> None:
    result = verify_waza_binary(
        empty_env.ports.fs,
        empty_env.ports.subprocess,
        empty_env.pin(),
        path_env=empty_env.SAFE_PATH,
        platform_key=empty_env.PLATFORM,
    )
    assert isinstance(result, Error)
    assert isinstance(result.error, AdapterUnavailableError)
    assert int(result.error.exit_code) == 69


def test_verify_binary_refuses_symlinked_binary(empty_env: WazaEnv) -> None:
    empty_env.install_binary()
    empty_env.ports.fs.symlinks.add(empty_env.BINARY)
    result = verify_waza_binary(
        empty_env.ports.fs,
        empty_env.ports.subprocess,
        empty_env.pin(),
        path_env=empty_env.SAFE_PATH,
        platform_key=empty_env.PLATFORM,
    )
    assert isinstance(result, Error)
    assert isinstance(result.error, IsolationTamperError)
    assert empty_env.ports.subprocess.requests == []
