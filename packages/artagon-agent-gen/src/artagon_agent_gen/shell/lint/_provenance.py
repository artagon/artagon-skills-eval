"""Packaged provider schema PROVENANCE.json parser, SHA-256 checker, and offline $ref verifier."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, cast
from urllib.parse import urljoin

from referencing import Registry, Resource
from referencing.exceptions import PointerToNowhere, Unresolvable
from referencing.jsonschema import DRAFT202012

from artagon_agent_gen.domain.errors import ExitCode, ReasonCode
from artagon_agent_gen.domain.result import AgentResult, fail, ok
from artagon_agent_gen.shell.lint._jsonschema_bridge import (
    get_draft202012_validator_cls,
    get_schema_error_exc_cls,
)

SCHEMA_BASE_URI: Final[str] = "https://schemas.artagon.invalid/"
_DRAFT_2020_12_URI: Final[str] = "https://json-schema.org/draft/2020-12/schema"
_PERSONAL_PATH_RE: Final[re.Pattern[str]] = re.compile(r"/Users/|/home/|/opt/homebrew/|file://")
_SHA256_RE: Final[re.Pattern[str]] = re.compile(r"\A[0-9a-f]{64}\Z")


@dataclass(frozen=True, slots=True, kw_only=True)
class ProviderSchemaEntry:
    """Single verified entry from packaged provider PROVENANCE.json."""

    vendored_path: str
    provider: str
    artifact_kind: str
    sha256: str
    schema_draft: str
    local_refs: tuple[str, ...]


def _parse_local_refs(raw_refs: object) -> tuple[str, ...] | None:
    if not isinstance(raw_refs, list):
        return None
    seq = cast("Sequence[object]", raw_refs)
    refs = tuple(r for r in seq if isinstance(r, str) and r)
    return refs if len(refs) == len(seq) else None


def _parse_provenance_entry(raw: object) -> ProviderSchemaEntry | None:
    if not isinstance(raw, Mapping):
        return None
    item = cast("Mapping[str, object]", raw)
    keys = ("vendored_path", "provider", "artifact_kind", "sha256", "schema_draft")
    vals = [item.get(k) for k in keys]
    if not all(isinstance(v, str) and v for v in vals):
        return None
    refs = _parse_local_refs(item.get("local_refs"))
    if refs is None:
        return None
    rel, prov, kind, sha, draft = cast("tuple[str, str, str, str, str]", tuple(vals))
    if _SHA256_RE.fullmatch(sha) is None:
        return None
    return ProviderSchemaEntry(
        vendored_path=rel,
        provider=prov,
        artifact_kind=kind,
        sha256=sha,
        schema_draft=draft,
        local_refs=refs,
    )


def _index_entries(raw_list: Sequence[object]) -> AgentResult[dict[str, ProviderSchemaEntry]]:
    entries: dict[str, ProviderSchemaEntry] = {}
    for item in raw_list:
        entry = _parse_provenance_entry(item)
        if entry is None or entry.vendored_path in entries:
            return fail(
                "Malformed or duplicate entry in PROVENANCE.json",
                exit_code=ExitCode.VALIDATION,
                reason_code=ReasonCode.VALIDATION_FAILED,
            )
        entries[entry.vendored_path] = entry
    return ok(entries)


def load_provenance_entries(schemas_dir: Path) -> AgentResult[dict[str, ProviderSchemaEntry]]:
    """Load and validate PROVENANCE.json metadata without allowing host-local paths."""
    prov_path = schemas_dir / "PROVENANCE.json"
    if not prov_path.is_file():
        return fail(
            "Missing packaged provider schema PROVENANCE.json",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    try:
        raw_text = prov_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return fail(
            "Unable to read packaged provider schema PROVENANCE.json",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    if _PERSONAL_PATH_RE.search(raw_text) is not None:
        return fail(
            "Provider schema PROVENANCE.json contains forbidden host-local path",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    try:
        parsed = cast("object", json.loads(raw_text))
    except json.JSONDecodeError:
        return fail(
            "Provider schema PROVENANCE.json is not valid JSON",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    if not isinstance(parsed, Mapping):
        return fail(
            "Provider schema PROVENANCE.json must be a JSON object",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    root = cast("Mapping[str, object]", parsed)
    if root.get("schema_version") != "vendored-provider-schemas/v2":
        return fail(
            "Unsupported PROVENANCE.json schema_version",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    raw_list = root.get("schemas")
    if not isinstance(raw_list, list) or not raw_list:
        return fail(
            "PROVENANCE.json contains no schema entries",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    return _index_entries(cast("Sequence[object]", raw_list))


def verify_one_schema(
    schemas_dir: Path,
    rel: str,
    entry: ProviderSchemaEntry,
) -> AgentResult[tuple[Mapping[str, object], list[tuple[str, Resource[object]]]]]:
    """Verify SHA-256 digest, Draft 2020-12 meta-schema, and build referencing resources."""
    try:
        raw_bytes = (schemas_dir / rel).read_bytes()
    except OSError:
        return fail(
            f"Unable to read provider schema '{rel}'",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    if hashlib.sha256(raw_bytes).hexdigest() != entry.sha256:
        return fail(
            f"Provider schema SHA-256 mismatch for '{rel}'",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    try:
        doc_obj = cast("object", json.loads(raw_bytes.decode("utf-8")))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return fail(
            f"Provider schema '{rel}' is not valid UTF-8 JSON",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    if not isinstance(doc_obj, Mapping):
        return fail(
            f"Provider schema '{rel}' must be a JSON object",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    doc = cast("Mapping[str, object]", doc_obj)
    if doc.get("$schema") != _DRAFT_2020_12_URI or entry.schema_draft != _DRAFT_2020_12_URI:
        return fail(
            f"Provider schema '{rel}' does not match Draft 2020-12",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    schema_err_cls = get_schema_error_exc_cls()
    try:
        get_draft202012_validator_cls().check_schema(doc)
    except schema_err_cls as exc:
        return fail(
            f"Provider schema '{rel}' failed meta-schema validation: {exc}",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    res: Resource[object] = Resource.from_contents(doc, default_specification=DRAFT202012)
    pairs: list[tuple[str, Resource[object]]] = [(f"{SCHEMA_BASE_URI}{rel}", res)]
    raw_id = doc.get("$id")
    if isinstance(raw_id, str) and raw_id:
        pairs.append((raw_id, res))
    return ok((doc, pairs))


def _collect_refs(node: object, base_uri: str, out: list[tuple[str, str]]) -> None:
    if isinstance(node, Mapping):
        mapping = cast("Mapping[str, object]", node)
        raw_id = mapping.get("$id")
        next_base = urljoin(base_uri, raw_id) if isinstance(raw_id, str) and raw_id else base_uri
        raw_ref = mapping.get("$ref")
        if isinstance(raw_ref, str):
            out.append((next_base, raw_ref))
        for key, value in mapping.items():
            if key not in ("$id", "$ref"):
                _collect_refs(value, next_base, out)
    elif isinstance(node, list):
        for item in cast("Sequence[object]", node):
            _collect_refs(item, base_uri, out)


def verify_offline_refs(
    registry: Registry[object],
    docs: Mapping[str, Mapping[str, object]],
    entries: Mapping[str, ProviderSchemaEntry],
) -> str | None:
    """Verify every $ref resolves offline via the allowlisted registry and matches local_refs."""
    for rel, doc in docs.items():
        refs: list[tuple[str, str]] = []
        _collect_refs(doc, f"{SCHEMA_BASE_URI}{rel}", refs)
        found_external: set[str] = set()
        for base_uri, ref in refs:
            try:
                _ = registry.resolver(base_uri=base_uri).lookup(ref)
            except (Unresolvable, PointerToNowhere, RuntimeError):
                return f"Unresolvable offline $ref '{ref}' in provider schema '{rel}'"
            if not ref.startswith("#"):
                target = ref.split("#", 1)[0]
                if target:
                    found_external.add(target)
        if found_external != set(entries[rel].local_refs):
            return f"PROVENANCE.json local_refs drift detected in '{rel}'"
    return None


__all__ = [
    "SCHEMA_BASE_URI",
    "ProviderSchemaEntry",
    "load_provenance_entries",
    "verify_offline_refs",
    "verify_one_schema",
]
