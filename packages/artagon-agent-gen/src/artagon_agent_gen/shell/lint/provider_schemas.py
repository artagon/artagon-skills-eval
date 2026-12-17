"""Offline packaged 31/31 provider JSON Schema verifier and zero-egress validator catalog."""

from __future__ import annotations

import importlib.resources
import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from referencing import Registry, Resource

from artagon_agent_gen.domain.errors import ExitCode, ReasonCode
from artagon_agent_gen.domain.result import AgentResult, Error, fail, ok
from artagon_agent_gen.shell.lint._jsonschema_bridge import (
    FormatCheckerLike,
    build_offline_format_checker,
    get_draft202012_validator_cls,
)
from artagon_agent_gen.shell.lint._provenance import (
    SCHEMA_BASE_URI,
    ProviderSchemaEntry,
    load_provenance_entries,
    verify_offline_refs,
    verify_one_schema,
)

EXPECTED_PROVIDER_SCHEMA_COUNT: Final[int] = 31


@dataclass(frozen=True, slots=True, kw_only=True)
class ProviderSchemaCatalog:
    """Verified offline 31/31 provider schema bundle with zero-egress referencing Registry."""

    schemas_dir: Path
    entries: Mapping[str, ProviderSchemaEntry]
    docs: Mapping[str, Mapping[str, object]]
    registry: Registry[object]
    format_checker: FormatCheckerLike

    @property
    def schema_count(self) -> int:
        return len(self.entries)


def packaged_provider_schemas_dir() -> Path:
    """Return the filesystem Path to packaged `data/schemas/providers` inside the wheel/tree."""
    traversable = importlib.resources.files("artagon_agent_gen").joinpath(
        "data", "schemas", "providers"
    )
    return Path(str(traversable))


def _check_schema_tree_safety(root: Path) -> AgentResult[None]:
    if root.is_symlink():
        return fail(
            "Packaged provider schemas root must not be a symlink",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.SYMLINK_REJECTED,
        )
    if not root.is_dir():
        return fail(
            "Missing packaged provider schemas directory",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    prov = root / "PROVENANCE.json"
    if prov.is_symlink():
        return fail(
            "Packaged provider PROVENANCE.json must not be a symlink",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.SYMLINK_REJECTED,
        )
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        base = Path(dirpath)
        for name in (*dirnames, *filenames):
            try:
                st = os.lstat(base / name)
            except OSError:
                return fail(
                    f"Unable to stat provider schema entry: {name}",
                    exit_code=ExitCode.VALIDATION,
                    reason_code=ReasonCode.VALIDATION_FAILED,
                )
            if stat.S_ISLNK(st.st_mode):
                return fail(
                    f"Symlink rejected in provider schemas directory: {name}",
                    exit_code=ExitCode.PATH_SAFETY,
                    reason_code=ReasonCode.SYMLINK_REJECTED,
                )
    return ok(None)


def _verify_all_schemas(
    root: Path,
    entries: Mapping[str, ProviderSchemaEntry],
    on_disk: set[str],
) -> AgentResult[tuple[dict[str, Mapping[str, object]], list[tuple[str, Resource[object]]]]]:
    docs: dict[str, Mapping[str, object]] = {}
    resources: list[tuple[str, Resource[object]]] = []
    for rel in sorted(on_disk):
        checked = verify_one_schema(root, rel, entries[rel])
        if isinstance(checked, Error):
            return Error(checked.error)
        docs[rel] = checked.ok[0]
        resources.extend(checked.ok[1])
    return ok((docs, resources))


def load_provider_schema_catalog(
    schemas_dir: Path | None = None,
) -> AgentResult[ProviderSchemaCatalog]:
    """Load and cryptographically verify all 31 packaged provider schemas offline (zero egress)."""
    root = packaged_provider_schemas_dir() if schemas_dir is None else schemas_dir
    safety_res = _check_schema_tree_safety(root)
    if isinstance(safety_res, Error):
        return safety_res
    entries_res = load_provenance_entries(root)
    if isinstance(entries_res, Error):
        return Error(entries_res.error)
    entries = entries_res.ok
    if len(entries) != EXPECTED_PROVIDER_SCHEMA_COUNT:
        return fail(
            f"Expected {EXPECTED_PROVIDER_SCHEMA_COUNT} provider schemas, found {len(entries)}",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    on_disk = {p.relative_to(root).as_posix() for p in root.rglob("*.schema.json")}
    if set(entries) != on_disk:
        return fail(
            "Packaged provider schema set drifted from PROVENANCE.json",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    verified_res = _verify_all_schemas(root, entries, on_disk)
    if isinstance(verified_res, Error):
        return Error(verified_res.error)
    docs, resources = verified_res.ok
    # referencing.Registry defaults to fail-closed _fail_to_retrieve (zero network/FS egress).
    empty_registry: Registry[object] = Registry()
    registry: Registry[object] = empty_registry.with_resources(resources)
    ref_err = verify_offline_refs(registry, docs, entries)
    if ref_err is not None:
        return fail(
            ref_err,
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    return ok(
        ProviderSchemaCatalog(
            schemas_dir=root,
            entries=entries,
            docs=docs,
            registry=registry,
            format_checker=build_offline_format_checker(),
        )
    )


def validate_instance_with_provider_schema(
    catalog: ProviderSchemaCatalog,
    rel_schema_path: str,
    instance: object,
) -> tuple[str, ...]:
    """Validate an instance offline against one verified Draft 2020-12 provider schema."""
    doc = catalog.docs.get(rel_schema_path)
    if doc is None:
        return (f"Unknown packaged provider schema '{rel_schema_path}'",)
    effective = dict(doc)
    _ = effective.setdefault("$id", f"{SCHEMA_BASE_URI}{rel_schema_path}")
    validator = get_draft202012_validator_cls()(
        effective,
        registry=catalog.registry,
        format_checker=catalog.format_checker,
    )
    errors = sorted(
        validator.iter_errors(instance),
        key=lambda e: [str(part) for part in e.path],
    )
    return tuple(
        f"{'/'.join(str(p) for p in err.path) or '<root>'}: {err.message}" for err in errors
    )


__all__ = [
    "EXPECTED_PROVIDER_SCHEMA_COUNT",
    "SCHEMA_BASE_URI",
    "ProviderSchemaCatalog",
    "ProviderSchemaEntry",
    "load_provider_schema_catalog",
    "packaged_provider_schemas_dir",
    "validate_instance_with_provider_schema",
]
