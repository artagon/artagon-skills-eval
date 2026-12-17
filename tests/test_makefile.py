"""Portability and fail-closed tests for the root Makefile across GNU Make 3.81 and 4.x."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def _available_makes() -> tuple[str, ...]:
    candidates = ("/usr/bin/make", shutil.which("gmake") or "", shutil.which("make") or "")
    seen: dict[str, None] = {}
    for item in candidates:
        if item and Path(item).exists():
            seen.setdefault(str(Path(item).resolve()), None)
    return tuple(seen)


def _run_make(
    make_bin: str,
    *args: str,
    cwd: Path = REPO_ROOT,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    merged = {k: v for k, v in os.environ.items() if k not in {"MAKEFLAGS", "MAKELEVEL", "MFLAGS"}}
    if env:
        merged.update(env)
    return subprocess.run(
        [make_bin, *args],
        cwd=cwd,
        env=merged,
        text=True,
        capture_output=True,
        check=False,
    )


@pytest.mark.parametrize("make_bin", _available_makes())
def test_makefile_help_lists_core_targets(make_bin: str) -> None:
    if not (REPO_ROOT / "Makefile").is_file():
        pytest.skip("Root Makefile excluded from clean Nix source slice")
    proc = _run_make(make_bin, "help")
    assert proc.returncode == 0, proc.stderr
    for target in (
        "check-fast",
        "check-diff",
        "rules-check",
        "ast",
        "typecheck",
        "rust-check",
        "rust-test",
        "test-rust-e2e",
        "agent-gen-test",
        "test-typing",
        "security",
        "gate",
    ):
        assert target in proc.stdout

    # Self-describing skill card via both `make help-<target>` and `make help TARGET=<target>`.
    card = _run_make(make_bin, "help-gate")
    assert card.returncode == 0, card.stderr
    for field in (
        "Target: make gate",
        "When to use:",
        "Do not use when:",
        "Variables:",
        "Exit codes:",
        "Examples:",
    ):
        assert field in card.stdout

    card_json = _run_make(make_bin, "help", "TARGET=check-diff", "FORMAT=json")
    assert card_json.returncode == 0, card_json.stderr
    assert '"target": "check-diff"' in card_json.stdout
    assert '"when_to_use"' in card_json.stdout

    # Unknown target fails closed with exit 2 (no shell execution).
    bad = _run_make(make_bin, "help", "TARGET=nonexistent_target")
    assert bad.returncode != 0
    assert "unknown target" in bad.stderr


@pytest.mark.parametrize("make_bin", _available_makes())
def test_makefile_gate_contract_and_cli_narrowing_refusal(make_bin: str) -> None:
    if not (REPO_ROOT / "Makefile").is_file():
        pytest.skip("Root Makefile excluded from clean Nix source slice")
    proc_files = _run_make(make_bin, "gate", "FILES=src/x.py")
    assert proc_files.returncode == 2
    assert "FILES and PYTEST_ARGS must be empty" in proc_files.stderr

    proc_args = _run_make(make_bin, "gate", "PYTEST_ARGS=-k foo")
    assert proc_args.returncode == 2
    assert "FILES and PYTEST_ARGS must be empty" in proc_args.stderr

    # Verify dry-run gate recipe clears PYTEST_ADDOPTS on EVERY pytest leg and enforces polyglot gates.
    proc_check = _run_make(make_bin, "-n", "check")
    assert proc_check.returncode == 0, proc_check.stderr
    assert "run_cargo_deny.py" in proc_check.stdout
    assert "--mode offline" in proc_check.stdout
    for target_name in ("rust-fmt", "rust-clippy", "rust-deny", "rust-build"):
        proc_t = _run_make(make_bin, "-n", target_name)
        assert proc_t.returncode == 0, (target_name, proc_t.stderr)

    proc_dry = _run_make(make_bin, "-n", "gate", env={"PYTEST_ADDOPTS": "--collect-only"})
    assert proc_dry.returncode == 0, proc_dry.stderr
    assert "env -u PYTEST_ADDOPTS HYPOTHESIS_PROFILE=ci" in proc_dry.stdout
    assert "run_cargo_deny.py" in proc_dry.stdout
    assert "--mode online" in proc_dry.stdout
    assert "--path-prefix packages/artagon-agent-gen/src/" in proc_dry.stdout
    assert 'pytest -m "not typing and not rust_e2e" --cov --fail-on-skip -q' in proc_dry.stdout
    # Every pytest invocation emitted by `make -n gate` (after joining \\\n continuations) must clear PYTEST_ADDOPTS.
    joined_commands = proc_dry.stdout.replace("\\\n", " ")
    pytest_lines = [line for line in joined_commands.splitlines() if "pytest" in line]
    assert len(pytest_lines) >= 5, pytest_lines
    for line in pytest_lines:
        assert "env -u PYTEST_ADDOPTS" in line, (
            f"Gate pytest command missing PYTEST_ADDOPTS clear: {line}"
        )


@pytest.mark.parametrize("make_bin", _available_makes())
def test_makefile_ignores_ambient_files_and_base_env_vars(make_bin: str) -> None:
    if not (REPO_ROOT / "Makefile").is_file():
        pytest.skip("Root Makefile excluded from clean Nix source slice")
    # Plain `BASE =` must ignore ambient BASE on check-diff itself (where BASE is consumed).
    proc_diff = _run_make(make_bin, "check-diff", env={"BASE": "--output=pwn"})
    assert proc_diff.returncode == 0, proc_diff.stderr

    # Plain `FILES =` must ignore ambient FILES on lint.
    proc_env_ignored = _run_make(
        make_bin,
        "lint",
        env={"FILES": "does_not_exist_ambient_file.py"},
    )
    assert proc_env_ignored.returncode == 0, proc_env_ignored.stderr


@pytest.mark.parametrize("make_bin", _available_makes())
def test_makefile_unexports_raw_caller_vars_without_expansion(
    make_bin: str, tmp_path: Path
) -> None:
    mk = tmp_path / "Makefile"
    mk.write_text(
        "SHELL := bash\n"
        "FILES =\n"
        "export MAKE_FILES := $(value FILES)\n"
        "unexport FILES\n"
        "MAKEOVERRIDES =\n"
        ".PHONY: probe\n"
        "probe:\n"
        '\t@python3 -c \'import os; print(os.environ.get("MAKE_FILES"), os.environ.get("FILES"))\'\n',
        encoding="utf-8",
    )
    proc = _run_make(make_bin, "-f", str(mk), "probe", "FILES=$(MAKE_VERSION)", cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "$(MAKE_VERSION) None"


@pytest.mark.parametrize("make_bin", _available_makes())
def test_makefile_fix_and_test_prop_scoped_files(make_bin: str, tmp_path: Path) -> None:
    if not (REPO_ROOT / "Makefile").is_file():
        pytest.skip("Root Makefile excluded from clean Nix source slice")
    sample = tmp_path / "needs_fmt.py"
    sample.write_text("x=1\n", encoding="utf-8")
    proc_fix = _run_make(make_bin, "fix", f"FILES={sample}")
    assert proc_fix.returncode == 0, proc_fix.stderr
    assert sample.read_text(encoding="utf-8") == "x = 1\n"

    proc_prop = _run_make(make_bin, "test-prop", "FILES=tests/test_check_repo_rules.py")
    assert proc_prop.returncode == 0, proc_prop.stderr


@pytest.mark.parametrize("make_bin", _available_makes())
def test_strict_single_shell_pipeline_and_radon_gate_fail_closed(
    make_bin: str, tmp_path: Path
) -> None:
    bad_py = tmp_path / "complex_sample.py"
    bad_py.write_text(
        "def too_complex(x: int) -> int:\n"
        + "".join(f"    if x == {i}:\n        return {i}\n" for i in range(12))
        + "    return -1\n",
        encoding="utf-8",
    )
    ok_py = tmp_path / "simple_sample.py"
    ok_py.write_text("def ok(x: int) -> int:\n    return x + 1\n", encoding="utf-8")
    mk = tmp_path / "Makefile"
    mk.write_text(
        "SHELL := bash\n"
        "STRICT := set -euo pipefail;\n"
        ".PHONY: failpipe radonfail radonok\n"
        "failpipe:\n"
        "\t@$(STRICT) false | true\n"
        "radonfail:\n"
        f'\t@$(STRICT) out="$$(uv run --project "{REPO_ROOT}" --frozen radon cc -n C "{bad_py}")"; \\\n'
        '\tif [ -n "$$out" ]; then exit 1; fi\n'
        "radonok:\n"
        f'\t@$(STRICT) out="$$(uv run --project "{REPO_ROOT}" --frozen radon cc -n C "{ok_py}")"; \\\n'
        '\tif [ -n "$$out" ]; then exit 1; fi\n',
        encoding="utf-8",
    )
    assert _run_make(make_bin, "-f", str(mk), "failpipe", cwd=tmp_path).returncode != 0
    assert _run_make(make_bin, "-f", str(mk), "radonfail", cwd=tmp_path).returncode != 0
    assert _run_make(make_bin, "-f", str(mk), "radonok", cwd=tmp_path).returncode == 0
