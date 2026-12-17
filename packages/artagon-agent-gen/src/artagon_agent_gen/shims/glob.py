"""Pure segment-aware POSIX glob matcher identical across Python 3.12 and 3.13+."""

from __future__ import annotations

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


def _strip_posix_prefix(norm_path: str, norm_cwd: str) -> str | None:
    if not norm_cwd.startswith("/"):
        return None
    if norm_cwd == "/":
        return norm_path[1:] if norm_path.startswith("/") else None
    prefix = norm_cwd + "/"
    return norm_path[len(prefix) :] if norm_path.startswith(prefix) else None


def _match_relative_on_absolute(norm: str, pattern: str, cwd: str | None) -> bool:
    if cwd:
        rel = _strip_posix_prefix(norm, normalize_posix_path(cwd))
        if rel and match_glob(rel, pattern):
            return True
    pat_segs = _collapse_doublestars(pattern.split("/"))
    stripped = norm.lstrip("/")
    return bool(pat_segs and pat_segs[0] == "**" and stripped and match_glob(stripped, pattern))


def match_hook_path(path: str, pattern: str, cwd: str | None = None) -> bool:
    """Match a hook payload path with normalization, cwd-relativization, and leading ``**`` support."""
    if not path or not pattern:
        return False
    norm = normalize_posix_path(path)
    if match_glob(norm, pattern):
        return True
    if not pattern.startswith("/") and norm.startswith("/"):
        return _match_relative_on_absolute(norm, pattern, cwd)
    return False


__all__ = ["match_glob", "match_hook_path", "normalize_posix_path"]
