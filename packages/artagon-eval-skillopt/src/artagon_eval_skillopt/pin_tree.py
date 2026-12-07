"""Locate the installed `skillopt_sleep` source tree and verify its reviewed digest.

The tree is hashed before any upstream module is imported. Offline tests inject a fake
locator plus an in-memory filesystem port, so no real SkillOpt install is needed.
"""

from __future__ import annotations

import hashlib
import hmac
import importlib.util
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Final

from expression import Error, Ok

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import (
    PositiveInt,
    RelativeRepoPath,
    Sha256Hex,
    static_redacted_literal,
)
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_core.ports.filesystem import FilesystemPort
from artagon_eval_skillopt._common import tamper, traverse, unavailable
from artagon_eval_skillopt.pin import SLEEP_PACKAGE, SkillOptPin

MAX_TREE_FILE_BYTES: Final = 4_194_304


class SleepTree(FrozenModel):
    """Absolute package root plus the relative POSIX paths of every `*.py` file below it."""

    root: Path
    files: tuple[RelativeRepoPath, ...]


class SleepTreeReceipt(FrozenModel):
    version: str
    sha256: Sha256Hex
    files: PositiveInt
    root: Path
    sources: tuple[tuple[str, bytes], ...]


type SleepTreeLocator = Callable[[], EvalResult[SleepTree]]


def _missing_dependency[T]() -> EvalResult[T]:
    return Error(
        unavailable(
            "optional_dependency_missing",
            static_redacted_literal("Pinned SkillOpt distribution is not installed"),
        )
    )


def _tree_mismatch[T](reason_code: str) -> EvalResult[T]:
    return Error(
        tamper(
            reason_code,
            static_redacted_literal("Installed SkillOpt source tree does not match the pin"),
        )
    )


def sleep_tree_digest(entries: Iterable[tuple[str, bytes]]) -> Sha256Hex:
    """SHA-256 over path-sorted files: UTF-8 relative POSIX path, NUL byte, then file bytes."""
    digest = hashlib.sha256()
    for rel_path, data in sorted(entries, key=lambda entry: entry[0]):
        digest.update(rel_path.encode("utf-8") + b"\0")
        digest.update(data)
    return digest.hexdigest()


def _package_root() -> Path | None:
    try:
        spec = importlib.util.find_spec(SLEEP_PACKAGE)
    except (ImportError, ValueError):
        return None
    locations = None if spec is None else spec.submodule_search_locations
    first = next(iter(locations), None) if locations else None
    return None if first is None else Path(first)


def _is_unsafe_tree_entry(path: Path) -> bool:
    if path.is_symlink():
        return True
    suffix = path.suffix.casefold()
    if suffix in {".so", ".pyd", ".pth"}:
        return True
    return suffix == ".pyc" and path.parent.name != "__pycache__"


def locate_installed_sleep_tree() -> EvalResult[SleepTree]:
    """Find `skillopt_sleep` through `find_spec` without importing or executing it."""
    alias = _package_root()
    if alias is None:
        return _missing_dependency()
    try:
        # Nix environments link installed package roots to their store outputs.
        root = alias.resolve(strict=True)
        paths = tuple(root.rglob("*"))
        if any(_is_unsafe_tree_entry(path) for path in paths):
            return _tree_mismatch("skillopt_tree_unsafe_file")
        files = tuple(
            sorted(
                path.relative_to(root).as_posix()
                for path in paths
                if path.is_file() and path.suffix == ".py"
            )
        )
    except (OSError, ValueError):
        return _missing_dependency()
    return Ok(SleepTree(root=root, files=files))


def _is_reviewable(tree: SleepTree, pin: SkillOptPin) -> bool:
    return (
        tree.root.is_absolute()
        and len(tree.files) == pin.reviewed_component.files
        and len(frozenset(tree.files)) == len(tree.files)
        and all(rel_path.endswith(".py") for rel_path in tree.files)
    )


def verify_sleep_tree(
    fs: FilesystemPort, pin: SkillOptPin, tree: SleepTree
) -> EvalResult[SleepTreeReceipt]:
    """Hash every source file through the no-follow port and compare with the reviewed digest."""

    def read(rel_path: RelativeRepoPath) -> EvalResult[tuple[str, bytes]]:
        return (
            fs.resolve_contained(tree.root, rel_path)
            .bind(lambda path: fs.read_regular_bytes(path, max_bytes=MAX_TREE_FILE_BYTES))
            .map(lambda data: (rel_path, data))
        )

    def compare(entries: tuple[tuple[str, bytes], ...]) -> EvalResult[SleepTreeReceipt]:
        observed = sleep_tree_digest(entries)
        expected = pin.reviewed_component.sha256
        if not hmac.compare_digest(observed.encode("ascii"), expected.encode("ascii")):
            return _tree_mismatch("skillopt_tree_sha256_mismatch")
        return Ok(
            SleepTreeReceipt(
                version=pin.version,
                sha256=observed,
                files=len(entries),
                root=tree.root,
                sources=entries,
            )
        )

    if not _is_reviewable(tree, pin):
        return _tree_mismatch("skillopt_tree_file_set_mismatch")
    unreadable: EvalResult[tuple[tuple[str, bytes], ...]] = _tree_mismatch(
        "skillopt_tree_unreadable"
    )
    return traverse(tree.files, read).or_else(unreadable).bind(compare)


def verify_installed_sleep_tree(
    fs: FilesystemPort, pin: SkillOptPin, locate: SleepTreeLocator = locate_installed_sleep_tree
) -> EvalResult[SleepTreeReceipt]:
    """Locate the tree (exit 69 when absent), then verify it (exit 5 on any mismatch)."""
    return locate().bind(lambda tree: verify_sleep_tree(fs, pin, tree))
