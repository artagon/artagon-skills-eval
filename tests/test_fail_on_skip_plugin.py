"""Subprocess regression suite for collection, runtime, and teardown skips under --fail-on-skip."""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest


def _load_conftest_module() -> ModuleType:
    conftest_src = Path(__file__).resolve().parents[1] / "conftest.py"
    spec = importlib.util.spec_from_file_location("workspace_conftest_under_test", conftest_src)
    assert spec is not None
    assert spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _prepare_isolated_suite(tmp_path: Path) -> list[str]:
    conftest_src = Path(__file__).resolve().parents[1] / "conftest.py"
    _ = shutil.copyfile(conftest_src, tmp_path / "conftest.py")
    _ = (tmp_path / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\ntestpaths = ["."]\n',
        encoding="utf-8",
    )
    return [
        sys.executable,
        "-B",
        "-m",
        "pytest",
        "-c",
        str(tmp_path / "pyproject.toml"),
        "-p",
        "no:cacheprovider",
        "-q",
    ]


def _run_pytest(tmp_path: Path, cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )


def test_module_level_importorskip_fails_session_under_fail_on_skip(tmp_path: Path) -> None:
    """Module-level pytest.importorskip must fail --fail-on-skip via pytest_collectreport."""
    base_cmd = _prepare_isolated_suite(tmp_path)
    _ = (tmp_path / "test_ok.py").write_text(
        "def test_passes() -> None:\n    assert True\n",
        encoding="utf-8",
    )
    _ = (tmp_path / "test_mod_skip.py").write_text(
        'import pytest\n\npytest.importorskip("nonexistent_pkg_xyz")\n\n'
        "def test_never_runs() -> None:\n    assert True\n",
        encoding="utf-8",
    )

    without_gate = _run_pytest(
        tmp_path,
        [*base_cmd, str(tmp_path / "test_ok.py"), str(tmp_path / "test_mod_skip.py")],
    )
    assert without_gate.returncode == 0, without_gate.stdout + without_gate.stderr
    assert "1 passed, 1 skipped" in without_gate.stdout

    with_gate_mixed = _run_pytest(
        tmp_path,
        [
            *base_cmd,
            "--fail-on-skip",
            str(tmp_path / "test_ok.py"),
            str(tmp_path / "test_mod_skip.py"),
        ],
    )
    assert with_gate_mixed.returncode == int(pytest.ExitCode.TESTS_FAILED), (
        with_gate_mixed.stdout + with_gate_mixed.stderr
    )
    assert "1 skipped" in with_gate_mixed.stdout

    with_gate_only_skip = _run_pytest(
        tmp_path,
        [*base_cmd, "--fail-on-skip", str(tmp_path / "test_mod_skip.py")],
    )
    assert with_gate_only_skip.returncode == int(pytest.ExitCode.TESTS_FAILED), (
        with_gate_only_skip.stdout + with_gate_only_skip.stderr
    )


def test_teardown_skip_xfail_and_error_exit_codes_under_fail_on_skip(tmp_path: Path) -> None:
    """R2-M-01: Teardown skip fails --fail-on-skip while xfail and INTERRUPTED/USAGE_ERROR hold."""
    base_cmd = _prepare_isolated_suite(tmp_path)
    teardown_file = tmp_path / "test_teardown_skip.py"
    _ = teardown_file.write_text(
        "from collections.abc import Iterator\n"
        "import pytest\n\n"
        "@pytest.fixture\n"
        "def skip_in_teardown() -> Iterator[None]:\n"
        "    yield\n"
        '    pytest.skip("teardown skipped after passing body")\n\n'
        "def test_body_passes_then_teardown_skips(skip_in_teardown: None) -> None:\n"
        "    assert skip_in_teardown is None\n",
        encoding="utf-8",
    )

    teardown_without_gate = _run_pytest(tmp_path, [*base_cmd, str(teardown_file)])
    assert teardown_without_gate.returncode == int(pytest.ExitCode.OK), (
        teardown_without_gate.stdout + teardown_without_gate.stderr
    )
    assert "1 passed, 1 skipped" in teardown_without_gate.stdout

    teardown_with_gate = _run_pytest(tmp_path, [*base_cmd, "--fail-on-skip", str(teardown_file)])
    assert teardown_with_gate.returncode == int(pytest.ExitCode.TESTS_FAILED), (
        teardown_with_gate.stdout + teardown_with_gate.stderr
    )
    assert "1 passed, 1 skipped" in teardown_with_gate.stdout

    xfail_file = tmp_path / "test_xfail_ok.py"
    _ = xfail_file.write_text(
        "import pytest\n\n"
        '@pytest.mark.xfail(reason="known failure")\n'
        "def test_marked_xfail() -> None:\n"
        "    assert False\n\n"
        '@pytest.mark.xfail(reason="")\n'
        "def test_empty_reason_xfail() -> None:\n"
        "    assert False\n",
        encoding="utf-8",
    )
    xfail_with_gate = _run_pytest(tmp_path, [*base_cmd, "--fail-on-skip", str(xfail_file)])
    assert xfail_with_gate.returncode == int(pytest.ExitCode.OK), (
        xfail_with_gate.stdout + xfail_with_gate.stderr
    )

    broken_file = tmp_path / "test_broken_syntax.py"
    _ = broken_file.write_text("def broken(:\n    pass\n", encoding="utf-8")
    interrupted = _run_pytest(
        tmp_path,
        [*base_cmd, "--fail-on-skip", str(teardown_file), str(broken_file)],
    )
    assert interrupted.returncode == int(pytest.ExitCode.INTERRUPTED), (
        interrupted.stdout + interrupted.stderr
    )

    usage_err = _run_pytest(
        tmp_path,
        [*base_cmd, "--fail-on-skip", "--nonexistent-pytest-flag-xyz", str(teardown_file)],
    )
    assert usage_err.returncode == int(pytest.ExitCode.USAGE_ERROR), (
        usage_err.stdout + usage_err.stderr
    )


@pytest.mark.parametrize(
    ("incoming_status", "expected_status"),
    [
        (pytest.ExitCode.OK, pytest.ExitCode.TESTS_FAILED),
        (pytest.ExitCode.NO_TESTS_COLLECTED, pytest.ExitCode.TESTS_FAILED),
        (pytest.ExitCode.TESTS_FAILED, pytest.ExitCode.TESTS_FAILED),
        (pytest.ExitCode.INTERRUPTED, pytest.ExitCode.INTERRUPTED),
        (pytest.ExitCode.INTERNAL_ERROR, pytest.ExitCode.INTERNAL_ERROR),
        (pytest.ExitCode.USAGE_ERROR, pytest.ExitCode.USAGE_ERROR),
    ],
    ids=[
        "ok-becomes-tests-failed",
        "no-tests-collected-becomes-tests-failed",
        "tests-failed-preserved",
        "interrupted-preserved",
        "internal-error-preserved",
        "usage-error-preserved",
    ],
)
def test_sessionfinish_preserves_error_codes_when_skip_recorded(
    incoming_status: pytest.ExitCode,
    expected_status: pytest.ExitCode,
) -> None:
    """R3-M-04: Non-empty _skipped must overwrite only OK/NO_TESTS_COLLECTED, never 2/3/4."""
    conftest_mod = _load_conftest_module()
    config = pytest.Config.fromdictargs({"fail_on_skip": True}, [])
    config.option.fail_on_skip = True
    config.stash[conftest_mod._SKIPPED_KEY] = []
    session = pytest.Session.from_config(config)
    plugin = conftest_mod._FailOnSkipPlugin(config)

    skip_report = pytest.TestReport(
        nodeid="tests/test_sample.py::test_skipped_first",
        location=("tests/test_sample.py", 1, "test_skipped_first"),
        keywords={},
        outcome="skipped",
        longrepr=("tests/test_sample.py", 2, "Skipped: recorded skip"),
        when="call",
    )
    plugin.pytest_runtest_logreport(skip_report)
    assert config.stash[conftest_mod._SKIPPED_KEY] == ["tests/test_sample.py::test_skipped_first"]

    session.exitstatus = incoming_status
    plugin.pytest_sessionfinish(session, int(incoming_status))
    assert int(session.exitstatus) == int(expected_status)


def test_subprocess_keyboard_interrupt_after_skip_preserves_exit_code_2(tmp_path: Path) -> None:
    """R3-M-04: Runtime KeyboardInterrupt after a recorded skip must exit 2 under --fail-on-skip."""
    base_cmd = _prepare_isolated_suite(tmp_path)
    interrupt_file = tmp_path / "test_skip_then_interrupt.py"
    _ = interrupt_file.write_text(
        "import pytest\n\n"
        "def test_1_records_skip() -> None:\n"
        '    pytest.skip("recorded skip before keyboard interrupt")\n\n'
        "def test_2_raises_keyboard_interrupt() -> None:\n"
        "    raise KeyboardInterrupt\n",
        encoding="utf-8",
    )

    res = _run_pytest(tmp_path, [*base_cmd, "--fail-on-skip", str(interrupt_file)])
    assert res.returncode == int(pytest.ExitCode.INTERRUPTED), res.stdout + res.stderr
    assert "1 skipped" in res.stdout


def test_four_execution_modes_pass_and_deliberate_skip_pairs(tmp_path: Path) -> None:
    """QA-03: Verify pass (rc=0) and deliberate-skip (rc=1) pairs across all 4 real execution modes."""
    repo_root = Path(__file__).resolve().parents[1]
    standalone_plugin_src = (
        repo_root
        / "packages"
        / "artagon-agent-gen"
        / "tests"
        / "_support"
        / "standalone_pytest_plugin.py"
    )
    pair_body = (
        "import pytest\n\n"
        "def test_pass_node() -> None:\n"
        "    assert 1 + 1 == 2\n\n"
        "def test_deliberate_skip_node() -> None:\n"
        '    pytest.skip("deliberate skip probe")\n'
    )

    # Mode 1: Workspace root conftest.py layout
    m1 = tmp_path / "m1_workspace"
    m1.mkdir()
    _ = shutil.copyfile(repo_root / "conftest.py", m1 / "conftest.py")
    _ = (m1 / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\ntestpaths = ["."]\n', encoding="utf-8"
    )
    m1_test = m1 / "test_pair.py"
    _ = m1_test.write_text(pair_body, encoding="utf-8")

    # Mode 2: Member package layout inheriting root conftest.py
    m2 = tmp_path / "m2_member"
    m2_sub = m2 / "packages" / "artagon-agent-gen" / "tests"
    m2_sub.mkdir(parents=True)
    _ = shutil.copyfile(repo_root / "conftest.py", m2 / "conftest.py")
    _ = (m2 / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\ntestpaths = ["packages"]\n', encoding="utf-8"
    )
    m2_test = m2_sub / "test_pair.py"
    _ = m2_test.write_text(pair_body, encoding="utf-8")

    # Mode 3: Standalone extracted sdist layout using `-p tests._support.standalone_pytest_plugin`
    m3 = tmp_path / "m3_sdist"
    m3_support = m3 / "tests" / "_support"
    m3_support.mkdir(parents=True)
    _ = (m3 / "tests" / "_support" / "__init__.py").write_text("", encoding="utf-8")
    _ = shutil.copyfile(standalone_plugin_src, m3_support / "standalone_pytest_plugin.py")
    m3_test = m3 / "tests" / "test_pair.py"
    _ = m3_test.write_text(pair_body, encoding="utf-8")

    # Mode 4: Standalone layout via direct plugin import from member root
    m4 = tmp_path / "m4_direct"
    m4_support = m4 / "tests" / "_support"
    m4_support.mkdir(parents=True)
    _ = (m4 / "tests" / "_support" / "__init__.py").write_text("", encoding="utf-8")
    _ = shutil.copyfile(standalone_plugin_src, m4_support / "standalone_pytest_plugin.py")
    m4_test = m4 / "tests" / "test_pair.py"
    _ = m4_test.write_text(pair_body, encoding="utf-8")

    modes: tuple[tuple[str, Path, list[str], Path], ...] = (
        ("workspace", m1, ["-c", str(m1 / "pyproject.toml")], m1_test),
        ("member", m2, ["-c", str(m2 / "pyproject.toml")], m2_test),
        (
            "sdist-importlib",
            m3,
            ["--import-mode=importlib", "-p", "tests._support.standalone_pytest_plugin"],
            m3_test,
        ),
        (
            "standalone-direct",
            m4,
            ["-p", "tests._support.standalone_pytest_plugin"],
            m4_test,
        ),
    )

    for label, cwd, extra_flags, test_file in modes:
        base = [
            sys.executable,
            "-B",
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            *extra_flags,
            "--fail-on-skip",
            "-v",
        ]
        pass_res = _run_pytest(cwd, [*base, f"{test_file}::test_pass_node"])
        assert pass_res.returncode == 0, f"{label} pass failed: {pass_res.stdout + pass_res.stderr}"
        assert "test_pass_node PASSED" in pass_res.stdout

        skip_res = _run_pytest(cwd, [*base, f"{test_file}::test_deliberate_skip_node"])
        assert skip_res.returncode == 1, (
            f"{label} skip failed to exit 1: {skip_res.stdout + skip_res.stderr}"
        )
        assert "test_deliberate_skip_node SKIPPED" in skip_res.stdout
