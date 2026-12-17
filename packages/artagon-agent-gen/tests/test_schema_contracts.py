"""Hermetic schema contracts: PROVENANCE.json integrity ([ASTRA-1]) and offline $ref resolution ([ASTRA-2])."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast
from urllib.parse import urljoin, urlsplit

import jsonschema
import pytest
from referencing import Registry, Resource
from referencing.exceptions import PointerToNowhere, Unresolvable
from referencing.jsonschema import DRAFT202012

TESTS_DIR = Path(__file__).resolve().parent
PACKAGE_ROOT = TESTS_DIR.parent
PY_SCHEMAS_DIR = PACKAGE_ROOT / "src" / "artagon_agent_gen" / "data" / "schemas" / "providers"

_SCHEMA_BASE_URI = "https://schemas.artagon.invalid/"
_PERSONAL_PATH_RE = re.compile(r"/Users/|/home/|/opt/homebrew/|file://")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}\Z")
_COMMIT_RE = re.compile(r"^(?:[0-9a-f]{40}|local-verified-\d{4}-\d{2}-\d{2})\Z")

_KNOWN_DRAFTS: dict[str, tuple[type[Any], Any]] = {
    "https://json-schema.org/draft/2020-12/schema": (jsonschema.Draft202012Validator, DRAFT202012),
}

_REQUIRED_V2_ENTRY_KEYS: frozenset[str] = frozenset(
    {
        "vendored_path",
        "provider",
        "artifact_kind",
        "upstream_repo",
        "upstream_path",
        "source_url",
        "commit",
        "sha256",
        "spdx_license",
        "schema_draft",
        "verbatim",
        "local_refs",
        "notes",
    }
)


def _schema_rel_paths(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*.schema.json")}


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _forbid_network_retrieve(uri: str) -> Resource[Any]:
    raise RuntimeError(f"Offline schema registry forbade external/network retrieval of {uri!r}")


def _load_provenance(schemas_dir: Path) -> dict[str, Any]:
    prov_path = schemas_dir / "PROVENANCE.json"
    assert prov_path.is_file(), f"Missing PROVENANCE.json in {schemas_dir}"
    raw = prov_path.read_text(encoding="utf-8")
    assert _PERSONAL_PATH_RE.search(raw) is None, f"Host-local path leaked in {prov_path}"
    return cast(dict[str, Any], json.loads(raw))


def _index_entries(provenance: Mapping[str, Any], schemas_dir: Path) -> dict[str, dict[str, Any]]:
    raw_entries = provenance.get("schemas")
    assert isinstance(raw_entries, list), f"Non-list schemas entry in {schemas_dir}"
    assert raw_entries, f"Empty schemas list in {schemas_dir}"
    indexed: dict[str, dict[str, Any]] = {}
    for item in raw_entries:
        assert isinstance(item, dict), f"Non-object PROVENANCE entry in {schemas_dir}"
        rel = item.get("vendored_path")
        assert isinstance(rel, str), f"Non-string vendored_path in {schemas_dir}"
        assert rel, f"Empty vendored_path in {schemas_dir}"
        assert rel not in indexed, f"Duplicate vendored_path {rel!r} in {schemas_dir}"
        indexed[rel] = cast(dict[str, Any], item)
    return indexed


def _validate_v2_entry(entry: Mapping[str, Any], rel_path: str, schemas_dir: Path) -> None:
    missing = _REQUIRED_V2_ENTRY_KEYS - set(entry.keys())
    assert not missing, f"{rel_path}: missing v2 PROVENANCE keys {sorted(missing)}"
    assert entry["verbatim"] is True, f"{rel_path}: verbatim must be True"
    assert isinstance(entry["upstream_path"], str)
    assert entry["upstream_path"]
    assert not entry["upstream_path"].startswith("/"), f"{rel_path}: absolute upstream_path"
    assert isinstance(entry["source_url"], str)
    assert entry["source_url"].startswith("https://")
    assert isinstance(entry["commit"], str)
    assert _COMMIT_RE.fullmatch(entry["commit"]) is not None
    assert isinstance(entry["sha256"], str)
    assert _SHA256_RE.fullmatch(entry["sha256"]) is not None
    assert isinstance(entry["spdx_license"], str)
    assert entry["spdx_license"] in {
        "Apache-2.0",
        "MIT",
        "BSD-2-Clause",
        "BSD-3-Clause",
    }
    assert isinstance(entry["local_refs"], list)
    assert all(isinstance(r, str) and r for r in entry["local_refs"])
    assert isinstance(entry["notes"], str)
    assert entry["notes"].strip()
    actual_sha = _sha256_file(schemas_dir / rel_path)
    assert actual_sha == entry["sha256"], (
        f"{rel_path}: digest mismatch ({actual_sha} != {entry['sha256']})"
    )


def verify_vendored_schema_provenance(
    schemas_dir: Path,
    *,
    expected_count: int | None = None,
) -> None:
    """Assert exact path set, SHA-256 digests, and v2 PROVENANCE integrity for vendored schemas."""
    on_disk = _schema_rel_paths(schemas_dir)
    if expected_count is not None:
        assert len(on_disk) == expected_count, (
            f"Expected {expected_count} schemas, got {len(on_disk)}"
        )

    provenance = _load_provenance(schemas_dir)
    assert provenance.get("schema_version") == "vendored-provider-schemas/v2"

    entries = _index_entries(provenance, schemas_dir)
    entry_paths = set(entries)
    assert entry_paths == on_disk, (
        f"Schema path set drift: disk_only={sorted(on_disk - entry_paths)}, "
        f"provenance_only={sorted(entry_paths - on_disk)}"
    )

    for rel in sorted(on_disk):
        _validate_v2_entry(entries[rel], rel, schemas_dir)


def _collect_refs_with_base(
    node: object, current_base_uri: str, out: list[tuple[str, str]]
) -> None:
    if isinstance(node, dict):
        next_base = current_base_uri
        raw_id = node.get("$id")
        if isinstance(raw_id, str) and raw_id:
            next_base = urljoin(current_base_uri, raw_id)
        raw_ref = node.get("$ref")
        if isinstance(raw_ref, str):
            out.append((next_base, raw_ref))
        for key, value in node.items():
            if key in ("$id", "$ref"):
                continue
            _collect_refs_with_base(value, next_base, out)
    elif isinstance(node, list):
        for item in node:
            _collect_refs_with_base(item, current_base_uri, out)


def verify_offline_schema_refs_and_drafts(
    schemas_dir: Path,
) -> tuple[Registry[Any], dict[str, set[str]]]:
    """Verify $schema draft parity, meta-schema validity, and 100% offline $ref resolution."""
    provenance = _load_provenance(schemas_dir)
    entries = _index_entries(provenance, schemas_dir)
    on_disk = _schema_rel_paths(schemas_dir)
    assert set(entries) == on_disk, "PROVENANCE.json does not match schema files on disk"

    docs: dict[str, dict[str, Any]] = {}
    resources: list[tuple[str, Resource[Any]]] = []

    for rel in sorted(on_disk):
        doc = cast(dict[str, Any], json.loads((schemas_dir / rel).read_text(encoding="utf-8")))
        draft_uri = doc.get("$schema")
        assert isinstance(draft_uri, str), (
            f"{rel}: unsupported or missing $schema draft {draft_uri!r}"
        )
        assert draft_uri in _KNOWN_DRAFTS, (
            f"{rel}: unsupported or missing $schema draft {draft_uri!r}"
        )
        expected_draft = entries[rel].get("schema_draft")
        assert draft_uri == expected_draft, (
            f"{rel}: $schema ({draft_uri!r}) != PROVENANCE schema_draft ({expected_draft!r})"
        )
        validator_cls, spec = _KNOWN_DRAFTS[draft_uri]
        validator_cls.check_schema(doc)

        canonical_uri = f"{_SCHEMA_BASE_URI}{rel}"
        res = Resource.from_contents(doc, default_specification=spec)
        resources.append((canonical_uri, res))
        if isinstance(doc.get("$id"), str) and doc["$id"]:
            resources.append((doc["$id"], res))
        docs[rel] = doc

    registry: Registry[Any] = Registry(retrieve=_forbid_network_retrieve).with_resources(resources)
    external_edges: dict[str, set[str]] = {}

    for rel, doc in docs.items():
        canonical_uri = f"{_SCHEMA_BASE_URI}{rel}"
        refs_with_base: list[tuple[str, str]] = []
        _collect_refs_with_base(doc, canonical_uri, refs_with_base)
        discovered_external: set[str] = set()

        for base_uri, ref in refs_with_base:
            resolver = registry.resolver(base_uri=base_uri)
            resolved = resolver.lookup(ref)
            assert isinstance(resolved.contents, (dict, bool)), (
                f"{rel}: resolved {ref!r} is not a schema"
            )
            if not ref.startswith("#"):
                ref_without_fragment = ref.split("#", 1)[0]
                if ref_without_fragment:
                    discovered_external.add(ref_without_fragment)

        declared_local_refs = set(entries[rel].get("local_refs", []))
        assert discovered_external == declared_local_refs, (
            f"{rel}: discovered external $refs {sorted(discovered_external)} != "
            f"PROVENANCE local_refs {sorted(declared_local_refs)}"
        )
        external_edges[rel] = discovered_external

    return registry, external_edges


def _is_valid_uri(value: object) -> bool:
    if not isinstance(value, str) or not value:
        return False
    if any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in value):
        return False
    parsed = urlsplit(value)
    return bool(parsed.scheme) and bool(parsed.netloc or parsed.path)


def _copy_schema_tree(src: Path, dst: Path) -> None:
    shutil.copytree(src, dst)


# ---------------------------------------------------------------------------
# [ASTRA-1] Vendored Schema PROVENANCE Integrity + Negative Mutation Tests
# ---------------------------------------------------------------------------


def test_vendored_schema_provenance_integrity_all_31() -> None:
    verify_vendored_schema_provenance(PY_SCHEMAS_DIR, expected_count=31)


def test_vendored_schema_provenance_fails_on_unrecorded_schema_mutation(tmp_path: Path) -> None:
    py_copy = tmp_path / "py_schemas"
    _copy_schema_tree(PY_SCHEMAS_DIR, py_copy)

    target_rel = "kimi/skill-frontmatter.derived.schema.json"
    target_file = py_copy / target_rel
    target_file.write_bytes(target_file.read_bytes() + b"\n")

    with pytest.raises(AssertionError, match="digest mismatch"):
        verify_vendored_schema_provenance(py_copy, expected_count=31)


def test_vendored_schema_provenance_fails_on_missing_schema_file(tmp_path: Path) -> None:
    py_copy = tmp_path / "py_schemas"
    _copy_schema_tree(PY_SCHEMAS_DIR, py_copy)

    (py_copy / "claude/hooks.derived.schema.json").unlink()
    with pytest.raises(AssertionError, match="Schema path set drift"):
        verify_vendored_schema_provenance(py_copy)


def test_vendored_schema_provenance_fails_on_missing_required_metadata(tmp_path: Path) -> None:
    py_copy = tmp_path / "py_schemas"
    _copy_schema_tree(PY_SCHEMAS_DIR, py_copy)

    py_prov_path = py_copy / "PROVENANCE.json"
    py_prov = cast(dict[str, Any], json.loads(py_prov_path.read_text(encoding="utf-8")))
    del cast(list[dict[str, Any]], py_prov["schemas"])[0]["spdx_license"]
    py_prov_path.write_text(json.dumps(py_prov, indent=2) + "\n", encoding="utf-8")

    with pytest.raises(AssertionError, match="missing v2 PROVENANCE keys"):
        verify_vendored_schema_provenance(py_copy, expected_count=31)


# ---------------------------------------------------------------------------
# [ASTRA-2] 100% Offline $ref Resolution, Drafts, local_refs & FORMAT_CHECKER
# ---------------------------------------------------------------------------


def test_offline_ref_resolution_draft_and_format_checker_all_31() -> None:
    registry, external_edges = verify_offline_schema_refs_and_drafts(PY_SCHEMAS_DIR)
    assert len(external_edges) == 31
    assert external_edges["antigravity/agent-config.source-derived.schema.json"] == {
        "./capabilities-config.source-derived.schema.json",
        "./mcp-stdio-server.source-derived.schema.json",
        "./mcp-http-server.source-derived.schema.json",
        "./subagent-config.source-derived.schema.json",
    }
    assert external_edges["antigravity/subagent-config.source-derived.schema.json"] == {
        "./system-instruction-section.source-derived.schema.json",
        "./subagent-capabilities.source-derived.schema.json",
    }

    # Verify Draft202012Validator.FORMAT_CHECKER + URI check rejects malformed URI through a $ref edge offline.
    agent_cfg_rel = "antigravity/agent-config.source-derived.schema.json"
    agent_cfg = cast(
        dict[str, Any], json.loads((PY_SCHEMAS_DIR / agent_cfg_rel).read_text(encoding="utf-8"))
    )
    agent_cfg_with_id = {**agent_cfg, "$id": f"{_SCHEMA_BASE_URI}{agent_cfg_rel}"}
    base_checker = jsonschema.Draft202012Validator.FORMAT_CHECKER
    checker = jsonschema.FormatChecker(formats=base_checker.checkers.keys())
    for fmt_name, (func, raises) in base_checker.checkers.items():
        checker.checks(fmt_name, raises)(func)
    checker.checks("uri")(_is_valid_uri)

    validator = jsonschema.Draft202012Validator(
        agent_cfg_with_id,
        registry=registry,
        format_checker=checker,
    )
    bad_doc = {"mcp_servers": [{"name": "srv", "type": "http", "url": "not a valid uri"}]}
    errors = list(validator.iter_errors(bad_doc))
    assert errors, "Expected FORMAT_CHECKER + offline $ref resolution to reject bad HTTP MCP URI"


def _write_synthetic_schema_tree(
    root: Path,
    schemas: Mapping[str, dict[str, Any]],
    *,
    local_refs_override: Mapping[str, list[str]] | None = None,
    draft_override: Mapping[str, str] | None = None,
) -> None:
    entries: list[dict[str, Any]] = []
    for rel, doc in schemas.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = (json.dumps(doc, indent=2) + "\n").encode("utf-8")
        path.write_bytes(raw)
        entries.append(
            {
                "vendored_path": rel,
                "provider": "synthetic",
                "artifact_kind": "synthetic",
                "upstream_repo": "synthetic",
                "upstream_path": rel,
                "source_url": f"https://example.invalid/{rel}",
                "commit": "local-verified-2026-11-29",
                "sha256": hashlib.sha256(raw).hexdigest(),
                "spdx_license": "Apache-2.0",
                "schema_draft": (draft_override or {}).get(
                    rel, "https://json-schema.org/draft/2020-12/schema"
                ),
                "verbatim": True,
                "local_refs": (local_refs_override or {}).get(rel, []),
                "notes": "Synthetic negative test schema.",
            }
        )
    prov = {"schema_version": "vendored-provider-schemas/v2", "schemas": entries}
    (root / "PROVENANCE.json").write_text(json.dumps(prov, indent=2) + "\n", encoding="utf-8")


@pytest.mark.parametrize(
    ("case_id", "schemas", "local_refs_override", "draft_override", "expected_exc", "match"),
    [
        pytest.param(
            "missing-local-resource",
            {
                "a/root.schema.json": {
                    "$schema": "https://json-schema.org/draft/2020-12/schema",
                    "type": "object",
                    "properties": {"x": {"$ref": "./missing.schema.json"}},
                }
            },
            {"a/root.schema.json": ["./missing.schema.json"]},
            None,
            Unresolvable,
            "missing.schema.json",
            id="missing-local-resource",
        ),
        pytest.param(
            "broken-internal-fragment",
            {
                "a/root.schema.json": {
                    "$schema": "https://json-schema.org/draft/2020-12/schema",
                    "type": "object",
                    "properties": {"x": {"$ref": "#/$defs/nonexistent"}},
                }
            },
            None,
            None,
            PointerToNowhere,
            "nonexistent",
            id="broken-internal-fragment",
        ),
        pytest.param(
            "broken-external-fragment",
            {
                "a/root.schema.json": {
                    "$schema": "https://json-schema.org/draft/2020-12/schema",
                    "type": "object",
                    "properties": {"x": {"$ref": "./child.schema.json#/$defs/missing"}},
                },
                "a/child.schema.json": {
                    "$schema": "https://json-schema.org/draft/2020-12/schema",
                    "type": "object",
                },
            },
            {"a/root.schema.json": ["./child.schema.json"]},
            None,
            PointerToNowhere,
            "missing",
            id="broken-external-fragment",
        ),
        pytest.param(
            "unknown-draft",
            {
                "a/root.schema.json": {
                    "$schema": "https://json-schema.org/draft/9999-99/schema",
                    "type": "object",
                }
            },
            None,
            {"a/root.schema.json": "https://json-schema.org/draft/9999-99/schema"},
            AssertionError,
            "unsupported or missing \\$schema draft",
            id="unknown-draft",
        ),
        pytest.param(
            "draft-provenance-mismatch",
            {
                "a/root.schema.json": {
                    "$schema": "https://json-schema.org/draft/2020-12/schema",
                    "type": "object",
                }
            },
            None,
            {"a/root.schema.json": "http://json-schema.org/draft-07/schema#"},
            AssertionError,
            "PROVENANCE schema_draft",
            id="draft-provenance-mismatch",
        ),
        pytest.param(
            "undeclared-local-ref",
            {
                "a/root.schema.json": {
                    "$schema": "https://json-schema.org/draft/2020-12/schema",
                    "type": "object",
                    "properties": {"x": {"$ref": "./child.schema.json"}},
                },
                "a/child.schema.json": {
                    "$schema": "https://json-schema.org/draft/2020-12/schema",
                    "type": "string",
                },
            },
            {"a/root.schema.json": []},
            None,
            AssertionError,
            "PROVENANCE local_refs",
            id="undeclared-local-ref",
        ),
        pytest.param(
            "remote-network-ref-blocked",
            {
                "a/root.schema.json": {
                    "$schema": "https://json-schema.org/draft/2020-12/schema",
                    "type": "object",
                    "properties": {"x": {"$ref": "https://untrusted.example.invalid/remote.json"}},
                }
            },
            {"a/root.schema.json": ["https://untrusted.example.invalid/remote.json"]},
            None,
            Unresolvable,
            "untrusted.example.invalid",
            id="remote-network-ref-blocked",
        ),
    ],
)
def test_offline_ref_and_draft_negative_cases(
    tmp_path: Path,
    case_id: str,
    schemas: dict[str, dict[str, Any]],
    local_refs_override: dict[str, list[str]] | None,
    draft_override: dict[str, str] | None,
    expected_exc: type[Exception],
    match: str,
) -> None:
    _ = case_id
    _write_synthetic_schema_tree(
        tmp_path,
        schemas,
        local_refs_override=local_refs_override,
        draft_override=draft_override,
    )
    with pytest.raises(expected_exc, match=match):
        verify_offline_schema_refs_and_drafts(tmp_path)
