"""Policy-bound cargo-deny advisory database freshness inspection."""

from __future__ import annotations

import configparser
import os
import subprocess
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, cast
from urllib.parse import urlsplit, urlunsplit

DEFAULT_ADVISORY_DB_URL: Final[str] = "https://github.com/rustsec/advisory-db"
_RUSTSEC_CANONICAL_LOWER: Final[str] = DEFAULT_ADVISORY_DB_URL


def _norm_url(url: str) -> str | None:
    """Normalize git URL cleanly: catch malformed URLs, keep path case & query, literal .git only."""
    raw = url.strip().rstrip("/")
    if not raw:
        return None
    if raw.endswith(".git"):
        raw = raw[:-4]
    try:
        parts = urlsplit(raw)
        _ = parts.port  # Force bracket/port validation without propagating ValueError.
    except ValueError:
        return None
    if not parts.scheme or not parts.netloc:
        return raw
    norm = urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, parts.query, ""))
    if not parts.query and norm.lower() == _RUSTSEC_CANONICAL_LOWER:
        return _RUSTSEC_CANONICAL_LOWER
    return norm


def _default_cargo_home() -> Path:
    cargo_home = os.environ.get("CARGO_HOME")
    return Path(cargo_home) if cargo_home else Path.home() / ".cargo"


def _expand_db_path(raw_path: str, policy_path: Path) -> Path:
    # Support $CARGO_HOME / ${CARGO_HOME} even when CARGO_HOME is unset (matching cargo-deny).
    text = raw_path.strip()
    if "CARGO_HOME" not in os.environ:
        default_home = str(_default_cargo_home())
        text = text.replace("${CARGO_HOME}", default_home).replace("$CARGO_HOME", default_home)
    expanded = os.path.expandvars(text)
    cand = Path(expanded).expanduser()
    return cand if cand.is_absolute() else (policy_path.parent / cand)


def resolve_advisory_policy(policy_path: Path) -> tuple[Path, tuple[str, ...]]:
    """Parse `[advisories]` `db-path` (with env/tilde/CARGO_HOME expansion) and `db-urls`."""
    base = _default_cargo_home() / "advisory-dbs"
    try:
        doc = cast(object, tomllib.loads(policy_path.read_text(encoding="utf-8")))
    except (OSError, tomllib.TOMLDecodeError):
        return base, (DEFAULT_ADVISORY_DB_URL,)
    adv = cast(dict[str, object], doc).get("advisories") if isinstance(doc, dict) else None
    if not isinstance(adv, dict):
        return base, (DEFAULT_ADVISORY_DB_URL,)
    adv_map = cast(dict[str, object], adv)
    raw_path = adv_map.get("db-path")
    if isinstance(raw_path, str) and raw_path.strip():
        base = _expand_db_path(raw_path, policy_path)
    raw_urls = adv_map.get("db-urls")
    urls = (
        tuple(s.strip() for s in cast(list[object], raw_urls) if isinstance(s, str) and s.strip())
        if isinstance(raw_urls, list)
        else ()
    )
    return base, (urls or (DEFAULT_ADVISORY_DB_URL,))


def _read_git_origin(git_dir: Path) -> str | None:
    cfg = git_dir / "config"
    if not cfg.is_file():
        return None
    parser = configparser.RawConfigParser()
    try:
        _ = parser.read(cfg, encoding="utf-8")
    except (OSError, configparser.Error):
        return None
    if not parser.has_option('remote "origin"', "url"):
        return None
    return _norm_url(parser.get('remote "origin"', "url"))


def _head_commit_timestamp(repo_dir: Path) -> float | None:
    try:
        proc = subprocess.run(  # noqa: S603
            ["git", "-C", str(repo_dir), "log", "-1", "--format=%ct", "HEAD"],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    try:
        return float(int(proc.stdout.strip()))
    except ValueError:
        return None


def _git_freshness_mtime(repo_dir: Path) -> float | None:
    """Mirror cargo-deny fetch-time semantics: FETCH_HEAD mtime, else max(HEAD mtime, HEAD commit time)."""
    git_dir = repo_dir / ".git"
    fetch_head = git_dir / "FETCH_HEAD"
    if fetch_head.is_file():
        return fetch_head.stat().st_mtime
    head_file = git_dir / "HEAD"
    if not head_file.is_file():
        return None
    head_mtime = head_file.stat().st_mtime
    commit_ts = _head_commit_timestamp(repo_dir)
    return max(head_mtime, commit_ts) if commit_ts is not None else head_mtime


def detect_advisory_db_freshness(policy_path: Path, db_dir: Path | None = None) -> str | None:
    """Return oldest freshness UTC ISO timestamp across configured DBs; fail closed on missing/ambiguous caches."""
    policy_base, db_urls = resolve_advisory_policy(policy_path)
    base = db_dir if db_dir is not None else policy_base
    if not base.is_dir():
        return None
    by_url: dict[str, list[float]] = {}
    for entry in base.iterdir():
        if not entry.is_dir():
            continue
        origin = _read_git_origin(entry / ".git")
        mtime = _git_freshness_mtime(entry)
        if origin is not None and mtime is not None:
            by_url.setdefault(origin, []).append(mtime)
    mtimes: list[float] = []
    for url in db_urls:
        norm = _norm_url(url)
        if norm is None:
            return None
        matches = by_url.get(norm)
        if not matches or len(matches) != 1:
            return None
        mtimes.append(matches[0])
    return None if not mtimes else datetime.fromtimestamp(min(mtimes), tz=UTC).isoformat()
