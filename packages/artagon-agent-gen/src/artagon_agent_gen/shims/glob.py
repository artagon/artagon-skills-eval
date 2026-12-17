"""Pure segment-aware POSIX glob matcher identical across Python 3.12 and 3.13+."""

from __future__ import annotations

import unicodedata
from fnmatch import fnmatchcase


def _collapse_doublestars(segments: list[str]) -> tuple[str, ...]:
    collapsed: list[str] = []
    for seg in segments:
        if seg == "**" and collapsed and collapsed[-1] == "**":
            continue
        collapsed.append(seg)
    return tuple(collapsed)


def _step_segment(active: set[int], path_segs: list[str], pat: str) -> set[int]:
    if pat == "**":
        # '**' matches zero or more segments anywhere (start, middle, or end).
        return {pos for idx in active for pos in range(idx, len(path_segs) + 1)}
    return {idx + 1 for idx in active if idx < len(path_segs) and fnmatchcase(path_segs[idx], pat)}


def match_glob(path: str, pattern: str) -> bool:
    """Match a POSIX path against a segment-aware glob pattern.

    Contract:
    - ``a/**`` matches BOTH ``a`` itself AND any descendant ``a/...``.
    - ``**/*.pem`` matches BOTH root ``secret.pem`` AND nested ``a/b/key.pem``.
    - ``*`` and ``?`` never cross ``/`` boundaries.
    """
    if not path or not pattern:
        return False
    if path.startswith("/") != pattern.startswith("/"):
        return False
    path_segs = path.split("/")
    pat_segs = _collapse_doublestars(pattern.split("/"))
    active: set[int] = {0}
    for pat in pat_segs:
        active = _step_segment(active, path_segs, pat)
        if not active:
            return False
    return len(path_segs) in active


def _push_norm_segment(stack: list[str], seg: str, *, is_abs: bool) -> None:
    if seg in ("", "."):
        return
    if seg != "..":
        stack.append(seg)
    elif stack and stack[-1] != "..":
        _ = stack.pop()
    elif not is_abs:
        stack.append("..")


def normalize_posix_path(path: str) -> str:
    """Normalize POSIX ``//``, ``.``, and ``..`` segments without touching the filesystem."""
    if not path:
        return ""
    is_abs = path.startswith("/")
    stack: list[str] = []
    for seg in path.split("/"):
        _push_norm_segment(stack, seg, is_abs=is_abs)
    joined = "/".join(stack)
    if is_abs:
        return "/" + joined
    return joined or "."


def _has_control_char(text: str) -> bool:
    # Match Rust `char::is_control()` (`Unicode` category Cc: C0, DEL, and C1 U+0080..U+009F) (D3-07).
    return any(unicodedata.category(ch) == "Cc" for ch in text)


def _check_glob_segments(pattern: str) -> None:
    if pattern == "/":
        return
    body = pattern[1:] if pattern.startswith("/") else pattern
    if any(seg in ("", ".", "..") for seg in body.split("/")):
        raise ValueError(
            "Hook path_globs pattern must be normalized POSIX without '.', '..', or '//'"
        )


def validate_hook_glob_pattern(pattern: str) -> str:
    """Validate that a hook ``path_globs`` pattern is normalized POSIX without ``.``, ``..``, ``//``, or trailing ``/``."""
    if not pattern:
        raise ValueError("Hook path_globs pattern must not be empty")
    if _has_control_char(pattern):
        raise ValueError("Hook path_globs pattern must not contain control characters")
    if len(pattern) > 1 and pattern.endswith("/"):
        raise ValueError("Hook path_globs pattern must not have a trailing slash")
    _check_glob_segments(pattern)
    return pattern


def _strip_posix_prefix(norm_path: str, norm_cwd: str) -> str | None:
    if not norm_cwd.startswith("/"):
        return None
    if norm_cwd == "/":
        return norm_path[1:] if norm_path.startswith("/") else None
    prefix = norm_cwd + "/"
    return norm_path[len(prefix) :] if norm_path.startswith(prefix) else None


def _matches_any_cwd_ancestor(abs_path: str, pattern: str, norm_cwd: str) -> bool:
    ancestor = norm_cwd
    while True:
        rel = _strip_posix_prefix(abs_path, ancestor)
        if rel and match_glob(rel, pattern):
            return True
        if ancestor == "/":
            return False
        slash = ancestor.rfind("/")
        ancestor = "/" if slash <= 0 else ancestor[:slash]


def _match_relative_on_absolute(abs_path: str, pattern: str, norm_cwd: str | None) -> bool:
    if norm_cwd and _matches_any_cwd_ancestor(abs_path, pattern, norm_cwd):
        return True
    pat_segs = _collapse_doublestars(pattern.split("/"))
    stripped = abs_path.lstrip("/")
    return bool(pat_segs and pat_segs[0] == "**" and stripped and match_glob(stripped, pattern))


def needs_cwd_for_hook_path(path: str, pattern: str, cwd: str | None = None) -> bool:
    """Return True when evaluating ``path`` against ``pattern`` without an absolute ``cwd`` is indeterminate."""
    if not path or not pattern or (cwd is not None and cwd.startswith("/")):
        return False
    norm = normalize_posix_path(path)
    path_is_abs = norm.startswith("/")
    if not path_is_abs:
        # Without an absolute cwd, a non-matching relative path (e.g. `k` or `../secrets/k`)
        # could still reside under a guarded directory (R3-3).
        return True
    pat_is_abs = pattern.startswith("/")
    pat_segs = _collapse_doublestars(pattern.split("/"))
    leading_dd = bool(pat_segs and pat_segs[0] == "**")
    return not pat_is_abs and not leading_dd


def _is_valid_hook_glob(pattern: str) -> bool:
    try:
        _ = validate_hook_glob_pattern(pattern)
    except ValueError:
        return False
    return True


def _resolve_abs_candidate(path: str, norm: str, abs_cwd: str | None) -> str | None:
    if norm.startswith("/"):
        return norm
    if abs_cwd is None:
        return None
    return normalize_posix_path(f"{abs_cwd}/{path}")


def match_hook_path(path: str, pattern: str, cwd: str | None = None) -> bool:
    """Match a hook payload path with normalization, cwd-joining/ancestors, and leading ``**`` support."""
    if not path or not _is_valid_hook_glob(pattern):
        return False
    norm = normalize_posix_path(path)
    if match_glob(norm, pattern):
        return True
    abs_cwd = normalize_posix_path(cwd) if cwd and cwd.startswith("/") else None
    candidate_abs = _resolve_abs_candidate(path, norm, abs_cwd)
    if candidate_abs is None:
        return False
    if candidate_abs != norm and match_glob(candidate_abs, pattern):
        return True
    return not pattern.startswith("/") and _match_relative_on_absolute(
        candidate_abs, pattern, abs_cwd
    )


__all__ = [
    "match_glob",
    "match_hook_path",
    "needs_cwd_for_hook_path",
    "normalize_posix_path",
    "validate_hook_glob_pattern",
]
