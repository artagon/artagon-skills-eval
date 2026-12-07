"""Render and verify one confined regular-file skill edit."""

from __future__ import annotations

import difflib
import hashlib
import re
from pathlib import Path
from typing import Literal, Self

from expression import Error
from pydantic import ValidationError, model_validator

from artagon_eval_core.domain.errors import EvalResult, IsolationTamperError
from artagon_eval_core.domain.primitives import (
    ConfinedScratchPath,
    RelativeRepoPath,
    static_redacted_literal,
    validate_relative_repo_path,
)
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_core.ports.filesystem import FilesystemPort

__all__ = [
    "PromotionPatch",
    "is_valid_skill_patch_target",
    "render_unified_skill_patch",
    "stage_promotion_patch",
    "verify_patch_confinement",
]


def is_valid_skill_patch_target(skill_rel_dir: str) -> bool:
    """Return True when `skill_rel_dir` names a promotable skill directory.

    The argument is a skill *directory* (as `skill_rel_dir` callers pass it), such as
    `skills/harness-eval` or `plugins/<plugin>/skills/<skill>`, never a file path. The value must
    first pass `RelativeRepoPath` validation (rejecting `..`, `//`, `\\`, NUL, control chars,
    absolute, drive-letter, and trailing-`/` forms); then `<skill_rel_dir>/SKILL.md` must be a
    valid promotion patch target.
    """
    try:
        checked = validate_relative_repo_path(skill_rel_dir)
    except ValueError:
        return False
    return _is_valid_skill_patch_target(f"{checked}/SKILL.md")


def _is_valid_skill_patch_target(path: str) -> bool:
    """Allow only repo-relative skill files (`skills/<skill>/...` or `plugins/<plugin>/skills/<skill>/...`)."""
    parts = path.split("/")
    if any(part.casefold() in {".git", ".github"} for part in parts):
        return False
    if len(parts) >= 3 and parts[0] == "skills":
        return not parts[1].startswith(".")
    if len(parts) >= 5 and parts[0] == "plugins" and parts[2] == "skills":
        return not parts[1].startswith(".") and not parts[3].startswith(".")
    return False


def _lines(text: str) -> list[str]:
    # Git treats only LF as a line delimiter. Preserve CR and missing final LF.
    *complete, tail = text.split("\n")
    lines = [line + "\n" for line in complete]
    if tail:
        lines.append(tail)
    return lines


def _git_path(path: str) -> str:
    if re.fullmatch(r"[a-zA-Z0-9_./-]+", path):
        return path
    # Git C-style quoted paths operate on the UTF-8 bytes of the filename.
    return '"' + "".join(f"\\{byte:03o}" for byte in path.encode("utf-8")) + '"'


def _blob_id(text: str) -> str:
    data = text.encode("utf-8")
    header = f"blob {len(data)}\0".encode("ascii")
    return hashlib.sha1(header + data, usedforsecurity=False).hexdigest()


def _render(path: str, before: str, after: str) -> str:
    old, new = _git_path(f"a/{path}"), _git_path(f"b/{path}")
    changes = difflib.unified_diff(_lines(before), _lines(after), old, new)
    body = "".join(
        line if line.endswith("\n") else line + "\n\\ No newline at end of file\n"
        for line in changes
    )
    if not body:
        return ""
    return f"diff --git {old} {new}\nindex {_blob_id(before)}..{_blob_id(after)} 100644\n" + body


class PromotionPatch(FrozenModel):
    path: RelativeRepoPath
    mode: Literal["100644"] = "100644"
    before: str
    after: str
    diff: str

    @model_validator(mode="after")
    def _validate_diff(self) -> Self:
        if not _is_valid_skill_patch_target(self.path):
            msg = "Invalid promotion patch target"
            raise ValueError(msg)
        if "\0" in self.before or "\0" in self.after:
            msg = "Promotion patch must contain text"
            raise ValueError(msg)
        if not self.diff or self.diff != _render(self.path, self.before, self.after):
            msg = "Expected a nonempty canonical single-file unified diff"
            raise ValueError(msg)
        return self


def _invalid() -> IsolationTamperError:
    return IsolationTamperError(
        reason_code="patch_confinement_failed",
        message=static_redacted_literal("Patch failed confinement verification"),
    )


def verify_patch_confinement(
    fs: FilesystemPort, root: Path, patch: PromotionPatch
) -> EvalResult[None]:
    try:
        checked = PromotionPatch(
            path=patch.path,
            mode=patch.mode,
            before=patch.before,
            after=patch.after,
            diff=patch.diff,
        )
    except (ValidationError, UnicodeError):
        return Error(_invalid())
    return fs.resolve_contained(root, checked.path).map(lambda _: None)


def render_unified_skill_patch(
    fs: FilesystemPort, root: Path, path: str, before: str, after: str
) -> EvalResult[PromotionPatch]:
    """Render an unapplied 100644 unified diff targeting a confined skill file without mutating disk."""
    try:
        patch = PromotionPatch(
            path=path, before=before, after=after, diff=_render(path, before, after)
        )
    except (ValidationError, UnicodeError):
        return Error(_invalid())
    return fs.resolve_contained(root, path).map(lambda _: patch)


def stage_promotion_patch(
    fs: FilesystemPort,
    repo_root: Path,
    scratch_run: ConfinedScratchPath,
    patch: PromotionPatch,
    *,
    filename: RelativeRepoPath = "promotion.patch",
) -> EvalResult[Path]:
    """Write an unapplied verified patch strictly inside a 0700 scratch run dir, never under plugins/."""
    return (
        verify_patch_confinement(fs, repo_root, patch)
        .bind(lambda _: fs.confine_scratch_dir(repo_root, scratch_run.path, create=True))
        .bind(lambda confined: fs.resolve_contained(confined.path, filename))
        .bind(
            lambda output_path: fs.atomic_write_0600(output_path, patch.diff.encode("utf-8")).map(
                lambda _: output_path
            )
        )
    )
