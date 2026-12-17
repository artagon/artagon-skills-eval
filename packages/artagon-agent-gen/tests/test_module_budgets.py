"""Module size (<= 300 LOC), zero # type: ignore, and absolute-import gates across all of src/."""

from __future__ import annotations

import ast
import io
import re
import tokenize
from collections.abc import Sequence
from pathlib import Path
from typing import Final

PACKAGE_ROOT: Final[Path] = Path(__file__).resolve().parents[1]
SRC_PACKAGE_DIR: Final[Path] = PACKAGE_ROOT / "src" / "artagon_agent_gen"
MAX_PHYSICAL_LINES: Final[int] = 300
V2_SUBPACKAGES: Final[tuple[str, ...]] = ("shims", "domain", "ports", "shell", "cli")

_TYPE_IGNORE_COMMENT_RE: Final[re.Pattern[str]] = re.compile(
    r"#\s*type\s*:\s*ignore\b",
    re.IGNORECASE,
)


def iter_all_source_files(
    src_pkg_dir: Path = SRC_PACKAGE_DIR,
) -> tuple[Path, ...]:
    """Return all sorted .py files across the entire artagon_agent_gen source tree."""
    return tuple(sorted(src_pkg_dir.rglob("*.py")))


def iter_v2_source_files(
    src_pkg_dir: Path = SRC_PACKAGE_DIR,
    subpackages: Sequence[str] = V2_SUBPACKAGES,
) -> tuple[Path, ...]:
    """Return all sorted .py files under src/artagon_agent_gen (including root __init__.py)."""
    _ = subpackages
    return iter_all_source_files(src_pkg_dir)


def count_physical_lines(text: str) -> int:
    """Count physical lines in a Python source string."""
    return len(text.splitlines())


def check_line_budget(
    path: Path,
    text: str,
    *,
    max_lines: int = MAX_PHYSICAL_LINES,
) -> list[str]:
    """Verify a module does not exceed the physical line budget."""
    line_count = count_physical_lines(text)
    if line_count > max_lines:
        return [f"{path}: {line_count} physical lines exceeds budget of {max_lines}"]
    return []


def check_no_type_ignore(path: Path, text: str) -> list[str]:
    """Verify a module contains zero '# type: ignore' comments (ignoring string literals)."""
    violations: list[str] = []
    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        if tok.type == tokenize.COMMENT and _TYPE_IGNORE_COMMENT_RE.search(tok.string):
            violations.append(f"{path}:{tok.start[0]}: forbidden '# type: ignore' comment")
    return violations


def check_no_relative_imports(path: Path, text: str) -> list[str]:
    """Verify a module contains zero relative imports ('from . ...')."""
    tree = ast.parse(text, filename=str(path))
    violations: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level > 0:
            dots = "." * node.level
            target = node.module or ""
            violations.append(
                f"{path}:{node.lineno}: forbidden relative import 'from {dots}{target} import ...'"
            )
    return violations


def audit_source_files(
    paths: Sequence[Path],
    *,
    max_lines: int = MAX_PHYSICAL_LINES,
) -> list[str]:
    """Run line-budget, # type: ignore, and relative-import gates across paths."""
    violations: list[str] = []
    for path in paths:
        text = path.read_text(encoding="utf-8")
        violations.extend(check_line_budget(path, text, max_lines=max_lines))
        violations.extend(check_no_type_ignore(path, text))
        violations.extend(check_no_relative_imports(path, text))
    return violations


def test_v2_subpackage_modules_stay_within_300_line_budget() -> None:
    violations: list[str] = []
    for path in iter_v2_source_files():
        text = path.read_text(encoding="utf-8")
        violations.extend(check_line_budget(path, text, max_lines=MAX_PHYSICAL_LINES))
    assert violations == [], "\n".join(violations)


def test_v2_subpackage_modules_have_zero_type_ignore_comments() -> None:
    violations: list[str] = []
    for path in iter_v2_source_files():
        text = path.read_text(encoding="utf-8")
        violations.extend(check_no_type_ignore(path, text))
    assert violations == [], "\n".join(violations)


def test_v2_subpackage_modules_use_absolute_imports_only() -> None:
    violations: list[str] = []
    for path in iter_v2_source_files():
        text = path.read_text(encoding="utf-8")
        violations.extend(check_no_relative_imports(path, text))
    assert violations == [], "\n".join(violations)


def test_line_budget_checker_allows_300_lines_and_catches_301_lines(tmp_path: Path) -> None:
    ok_file = tmp_path / "ok_300.py"
    ok_file.write_text("\n".join(f"X_{idx} = {idx}" for idx in range(300)) + "\n", encoding="utf-8")
    assert audit_source_files([ok_file]) == []

    over_file = tmp_path / "over_301.py"
    over_file.write_text(
        "\n".join(f"X_{idx} = {idx}" for idx in range(301)) + "\n",
        encoding="utf-8",
    )
    violations = audit_source_files([over_file])
    assert len(violations) == 1
    assert "over_301.py" in violations[0]
    assert "301" in violations[0]
    assert "300" in violations[0]


def test_type_ignore_checker_catches_comments_and_allows_strings(tmp_path: Path) -> None:
    clean_file = tmp_path / "clean_string.py"
    clean_file.write_text('MSG = "not a real # type: ignore comment"\n', encoding="utf-8")
    assert audit_source_files([clean_file]) == []

    bad_file = tmp_path / "bad_type_ignore.py"
    bad_file.write_text(
        "x: int = 1  # type: ignore\ny: int = 2  # type: ignore[assignment]\n",
        encoding="utf-8",
    )
    violations = check_no_type_ignore(bad_file, bad_file.read_text(encoding="utf-8"))
    assert len(violations) == 2
    assert ":1:" in violations[0]
    assert ":2:" in violations[1]


def test_relative_import_checker_catches_dot_imports_and_allows_absolute(tmp_path: Path) -> None:
    clean_file = tmp_path / "clean_abs.py"
    clean_file.write_text("from artagon_agent_gen.shims import paths\n", encoding="utf-8")
    assert audit_source_files([clean_file]) == []

    bad_file = tmp_path / "bad_rel.py"
    bad_file.write_text(
        "from . import sibling\nfrom .nested import helper\nfrom ..parent import root_helper\n",
        encoding="utf-8",
    )
    violations = check_no_relative_imports(bad_file, bad_file.read_text(encoding="utf-8"))
    assert len(violations) == 3
    assert ":1:" in violations[0]
    assert ":2:" in violations[1]
    assert ":3:" in violations[2]
