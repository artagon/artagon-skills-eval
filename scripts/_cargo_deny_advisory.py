"""Policy-bound cargo-deny advisory database freshness inspection."""

from __future__ import annotations

import configparser
import os
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, cast
from urllib.parse import urlsplit, urlunsplit

DEFAULT_ADVISORY_DB_URL: Final[str] = "https://github.com/rustsec/advisory-db"
_RUSTSEC_CANONICAL_LOWER: Final[str] = DEFAULT_ADVISORY_DB_URL


def _norm_url(url: str) -> str:
    """Normalize git URL: lowercase scheme/host, preserve custom path case, narrow RustSec alias."""
    raw = url.strip().rstrip("/")
    if raw.lower().endswith(".git"):
        raw = raw[:-4]
    parts = urlsplit(raw)
    if parts.scheme and parts.netloc:
        norm = urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, "", ""))
    else:
        norm = raw
    if norm.lower() == _RUSTSEC_CANONICAL_LOWER:
        return _RUSTSEC_CANONICAL_LOWER
    return norm


def _default_db_dir() -> Path:
    cargo_home = os.environ.get("CARGO_HOME")
    if cargo_home:
        return Path(cargo_home) / "advisory-dbs"
    return Path.home() / ".cargo" / "advisory-dbs"


def _expand_db_path(raw_path: str, policy_path: Path) -> Path:
    expanded = os.path.expandvars(raw_path.strip())
    cand = Path(expanded).expanduser()
    return cand if cand.is_absolute() else (policy_path.parent / cand)


def resolve_advisory_policy(policy_path: Path) -> tuple[Path, tuple[str, ...]]:
    """Parse `[advisories]` `db-path` (with env/tilde expansion) and `db-urls` from `deny.toml`."""
    base = _default_db_dir()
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


def _git_freshness_mtime(git_dir: Path) -> float | None:
    """Mirror cargo-deny fetch-time semantics: FETCH_HEAD mtime, else HEAD mtime."""
    fetch_head = git_dir / "FETCH_HEAD"
    if fetch_head.is_file():
        return fetch_head.stat().st_mtime
    head_file = git_dir / "HEAD"
    if not head_file.is_file():
        return None
    return head_file.stat().st_mtime


def detect_advisory_db_freshness(policy_path: Path, db_dir: Path | None = None) -> str | None:
    """Return oldest freshness UTC ISO timestamp across configured DBs; fail closed on missing/ambiguous caches."""
    policy_base, db_urls = resolve_advisory_policy(policy_path)
    base = db_dir if db_dir is not None else policy_base
    if not base.is_dir():
        return None
    by_url: dict[str, list[float]] = {}
    for entry in base.iterdir():
        git_dir = entry / ".git"
        if not entry.is_dir():
            continue
        origin = _read_git_origin(git_dir)
        mtime = _git_freshness_mtime(git_dir)
        if origin is not None and mtime is not None:
            by_url.setdefault(origin, []).append(mtime)
    mtimes: list[float] = []
    for url in db_urls:
        matches = by_url.get(_norm_url(url))
        # Fail closed if configured DB is absent OR if ambiguous duplicate clones share the same origin (SOL-6).
        if not matches or len(matches) != 1:
            return None
        mtimes.append(matches[0])
    return None if not mtimes else datetime.fromtimestamp(min(mtimes), tz=UTC).isoformat()
