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


__all__ = ["match_glob"]
