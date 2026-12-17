"""Read-only ``validate --migration-audit`` walker (WP6).

Inventories legacy Python DSL specs (never executed), YAML 1.1 ambiguous plain scalars, and
YAML anchors/aliases across ``.yaml``/``.yml`` files and Markdown frontmatter. The walk uses
``dir_fd``-relative ``O_NOFOLLOW`` opens, skips symlinks and special files, never crosses
mount boundaries, and never writes.
"""

from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.shell.loaders._yaml_strict import YamlFinding, audit_yaml
from artagon_agent_gen.shims.parsing import FrontmatterSplitError, split_frontmatter

MAX_AUDIT_FILE_BYTES: Final[int] = 1 << 20
MAX_AUDIT_DIR_DEPTH: Final[int] = 32
_SKIP_DIRS: Final[frozenset[str]] = frozenset(
    {".git", ".hg", ".svn", ".venv", "node_modules", "__pycache__", ".mypy_cache"}
    | {".ruff_cache", ".pytest_cache", ".tox"}
)
_YAML_SUFFIXES: Final[frozenset[str]] = frozenset({".yaml", ".yml"})
_DIR_FLAGS: Final[int] = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_FILE_FLAGS: Final[int] = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
_LEGACY_PY_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?:def build_bundle\b|BUNDLE\s*[:=])|\bartagon_agent_gen\b", re.MULTILINE
)


@dataclass(slots=True)
class MigrationAuditReport:
    """Aggregated read-only migration inventory with deterministic ordering."""

    scanned_files: int = 0
    skipped_symlinks: int = 0
    skipped_files: int = 0
    legacy_python_specs: list[str] = field(default_factory=list[str])
    yaml_findings: list[YamlFinding] = field(default_factory=list[YamlFinding])

    @property
    def clean(self) -> bool:
        """Return True when no legacy specs and no YAML findings were inventoried."""
        return not self.legacy_python_specs and not self.yaml_findings

    def kind_counts(self) -> dict[str, int]:
        """Return sorted per-kind finding counts."""
        counts: dict[str, int] = {}
        for finding in self.yaml_findings:
            counts[finding.kind] = counts.get(finding.kind, 0) + 1
        return dict(sorted(counts.items()))

    def to_dict(self) -> dict[str, object]:
        """Project the report to a JSON-safe mapping."""
        return {
            "clean": self.clean,
            "scanned_files": self.scanned_files,
            "skipped_symlinks": self.skipped_symlinks,
            "skipped_files": self.skipped_files,
            "legacy_python_specs": list(self.legacy_python_specs),
            "yaml_finding_counts": self.kind_counts(),
            "yaml_findings": [finding.to_dict() for finding in self.yaml_findings],
        }


def _audit_io_error(message: str) -> DomainError:
    return DomainError(
        message, exit_code=ExitCode.IO_CONFIG, reason_code=ReasonCode.IO_CONFIG_ERROR
    )


def _read_regular(dir_fd: int, name: str, root_dev: int) -> bytes | None:
    try:
        fd = os.open(name, _FILE_FLAGS, dir_fd=dir_fd)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_dev != root_dev:
            return None
        if st.st_size > MAX_AUDIT_FILE_BYTES:
            return None
        return os.read(fd, MAX_AUDIT_FILE_BYTES + 1)
    finally:
        os.close(fd)


def _yaml_text_findings(rel: str, text: str) -> list[YamlFinding]:
    suffix = Path(rel).suffix.lower()
    if suffix in _YAML_SUFFIXES:
        return list(audit_yaml(text, rel))
    if suffix == ".md" and text.startswith("---\n"):
        try:
            fm_text, _ = split_frontmatter(text)
        except FrontmatterSplitError:
            return []
        return list(audit_yaml(fm_text, rel, line_offset=1))
    return []


def _is_candidate(rel: str) -> bool:
    suffix = Path(rel).suffix.lower()
    return suffix in _YAML_SUFFIXES or suffix in {".md", ".py"}


def _audit_file(dir_fd: int, name: str, rel: str, root_dev: int, rep: MigrationAuditReport) -> None:
    if not _is_candidate(rel):
        return
    raw = _read_regular(dir_fd, name, root_dev)
    if raw is None or len(raw) > MAX_AUDIT_FILE_BYTES:
        rep.skipped_files += 1
        return
    text = raw.decode("utf-8", errors="replace")
    rep.scanned_files += 1
    if rel.endswith(".py"):
        if _LEGACY_PY_RE.search(text):
            rep.legacy_python_specs.append(rel)
        return
    rep.yaml_findings.extend(_yaml_text_findings(rel, text))


def _walk(dir_fd: int, prefix: str, depth: int, root_dev: int, rep: MigrationAuditReport) -> None:
    for name in sorted(os.listdir(dir_fd)):
        rel = f"{prefix}/{name}" if prefix else name
        st = os.lstat(name, dir_fd=dir_fd)
        if stat.S_ISLNK(st.st_mode):
            rep.skipped_symlinks += 1
        elif stat.S_ISDIR(st.st_mode):
            _descend(dir_fd, name, rel, depth, root_dev, rep)
        elif stat.S_ISREG(st.st_mode):
            _audit_file(dir_fd, name, rel, root_dev, rep)


def _descend(
    dir_fd: int, name: str, rel: str, depth: int, root_dev: int, rep: MigrationAuditReport
) -> None:
    if name in _SKIP_DIRS or depth >= MAX_AUDIT_DIR_DEPTH:
        return
    sub_fd = os.open(name, _DIR_FLAGS, dir_fd=dir_fd)
    try:
        if os.fstat(sub_fd).st_dev == root_dev:
            _walk(sub_fd, rel, depth + 1, root_dev, rep)
    finally:
        os.close(sub_fd)


def run_migration_audit(root: Path) -> MigrationAuditReport:
    """Walk ``root`` read-only and inventory legacy specs and strict-YAML findings."""
    try:
        root_fd = os.open(root, _DIR_FLAGS)
    except OSError as exc:
        raise _audit_io_error("Migration audit root is not an accessible directory") from exc
    report = MigrationAuditReport()
    try:
        _walk(root_fd, "", 0, os.fstat(root_fd).st_dev, report)
    except OSError as exc:
        raise _audit_io_error("Migration audit traversal failed") from exc
    finally:
        os.close(root_fd)
    report.legacy_python_specs.sort()
    return report


__all__ = ["MigrationAuditReport", "run_migration_audit"]
