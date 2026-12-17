"""Tests for scripts/check_{repo_rules,doc_links,ast_rules,diff}.py and make catalog."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest
from hypothesis import given, strategies as st

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_script(name: str) -> ModuleType:
    mod_name = f"_loaded_{name}"
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    path = REPO_ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(mod_name, path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)
    return module


def _seed_valid_repo(root: Path) -> None:
    for rel in (
        ".claude/rules",
        ".agents/rules",
        ".codex/rules",
        "packages",
        "rules/python",
        "rule-tests/__snapshots__",
        "docs",
        "src/demo",
    ):
        (root / rel).mkdir(parents=True, exist_ok=True)
    body = "# Generic Python Rule\n\nKeep models frozen.\n"
    (root / ".claude/rules/py_rule_demo.md").write_text(
        f'---\npaths:\n  - "**/*.py"\n---\n\n{body}', encoding="utf-8"
    )
    (root / ".agents/rules/py_rule_demo.md").write_text(
        f'---\ntrigger: glob\nglobs: "**/*.py"\ndescription: "Demo rule."\n---\n\n{body}',
        encoding="utf-8",
    )
    (root / "AGENTS.md").write_text(
        "# Instructions\n\nSee [`py_rule_demo.md`](.agents/rules/py_rule_demo.md) and "
        "`TargetCompiler[T](Protocol)`.\n",
        encoding="utf-8",
    )
    (root / "CLAUDE.md").symlink_to("AGENTS.md")
    (root / "AGENT.md").symlink_to("AGENTS.md")
    (root / "packages/AGENTS.md").write_text("# Packages\n", encoding="utf-8")
    (root / "rules/AGENTS.md").write_text("# Rules\n", encoding="utf-8")
    (root / "docs/python-architecture-rules.md").write_text(
        "# Index\n\nSee [AGENTS.md](../AGENTS.md) and `class Foo[T](Protocol)`.\n",
        encoding="utf-8",
    )
    (root / "src/demo/mod.py").write_text("x = 1\n", encoding="utf-8")
    (root / "rules/python/py_rule_demo.yml").write_text(
        "id: py_rule_demo\nlanguage: Python\nrule:\n  pattern: foo()\n", encoding="utf-8"
    )
    (root / "rule-tests/py_rule_demo-test.yml").write_text(
        "id: py_rule_demo\nvalid:\n  - bar()\ninvalid:\n  - foo()\n", encoding="utf-8"
    )
    (root / "rule-tests/__snapshots__/py_rule_demo-snapshot.yml").write_text(
        "id: py_rule_demo\nsnapshots:\n  foo():\n    labels: []\n", encoding="utf-8"
    )


def test_valid_seeded_repo_passes_retained_checks_and_retires_legacy_rules_flag(
    tmp_path: Path,
) -> None:
    _seed_valid_repo(tmp_path)
    repo_mod = _load_script("check_repo_rules")
    assert repo_mod.run_checks(tmp_path, "loc") == ()
    assert _load_script("check_doc_links").run_link_checks(tmp_path) == ()
    assert _load_script("check_ast_rules").run_ast_checks(tmp_path) == ()
    with pytest.raises(ValueError, match="retired"):
        _ = repo_mod.run_checks(tmp_path, "rules")
    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts/check_repo_rules.py"), "--check", "rules"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 2
    assert not (REPO_ROOT / "scripts/check_codex_rules.py").exists()


def test_ast_rules_rejects_alias_bomb_duplicate_and_nonscalar_yaml(tmp_path: Path) -> None:
    _seed_valid_repo(tmp_path)
    ast_mod = _load_script("check_ast_rules")
    bomb = "\n".join(
        [
            "id: py_rule_demo",
            "a0: &a0 [x, x]",
            *(f"a{i}: &a{i} [*a{i - 1}, *a{i - 1}]" for i in range(1, 16)),
        ]
    )
    (tmp_path / "rules/python/py_rule_demo.yml").write_text(bomb + "\n", encoding="utf-8")
    assert any("YAML 'id'" in i for i in ast_mod.run_ast_checks(tmp_path))

    sem_dup = "id: py_rule_demo\nrule:\n  true: 1\n  True: 2\n"
    (tmp_path / "rules/python/py_rule_demo.yml").write_text(sem_dup, encoding="utf-8")
    assert any("YAML 'id'" in i for i in ast_mod.run_ast_checks(tmp_path))

    non_scalar = "id: py_rule_demo\nrule:\n  [a, b]: 1\n"
    (tmp_path / "rules/python/py_rule_demo.yml").write_text(non_scalar, encoding="utf-8")
    assert any("YAML 'id'" in i for i in ast_mod.run_ast_checks(tmp_path))


def test_loc_check_rejects_symlink_and_nonblocking_fifo(tmp_path: Path) -> None:
    _seed_valid_repo(tmp_path)
    repo_mod = _load_script("check_repo_rules")
    outside = tmp_path / "outside.py"
    outside.write_text("x = 1\n", encoding="utf-8")
    target = tmp_path / "src/demo/mod.py"
    target.unlink()
    target.symlink_to(outside)
    assert any("symlink rejected" in i for i in repo_mod.run_checks(tmp_path, "loc"))

    fifo_root = tmp_path / "fifo_case"
    _seed_valid_repo(fifo_root)
    fifo_path = fifo_root / "src/demo/mod.py"
    fifo_path.unlink()
    os.mkfifo(fifo_path)
    issues_fifo = repo_mod.run_checks(fifo_root, "loc")
    assert any("not a regular file" in i for i in issues_fifo)


def test_doc_links_checks_tilde_fences_ref_links_rule_bodies_and_redacts(tmp_path: Path) -> None:
    _seed_valid_repo(tmp_path)
    home_user = "homeuser99"
    (tmp_path / "AGENTS.md").write_text(
        "# Bad\n\n"
        "~~~md\n[ignored_in_tilde](does_not_exist.md)\n~~~\n"
        f"[missing](nope.md) [local](file:///Users/{home_user}/x) [dangling][missingref]\n"
        f"[badref]: /Users/{home_user}/private.txt\n",
        encoding="utf-8",
    )
    (tmp_path / "CLAUDE.md").unlink()
    (tmp_path / "CLAUDE.md").write_text("# Not a symlink\n", encoding="utf-8")
    (tmp_path / ".agents/rules/py_rule_demo.md").write_text(
        '---\ntrigger: glob\nglobs: "**/*.py"\ndescription: "Demo."\n---\n\n'
        f"See [broken](missing_rule_doc.md) and /Users/{home_user}/home\n",
        encoding="utf-8",
    )
    issues = _load_script("check_doc_links").run_link_checks(tmp_path)
    joined = "\n".join(issues)
    assert "broken_relative_link" in joined
    assert "forbidden_local_link" in joined
    assert "broken_reference_link" in joined
    assert "machine_local_home_path" in joined
    assert "CLAUDE.md: must be a direct relative symlink" in joined
    assert ".agents/rules/py_rule_demo.md:" in joined
    assert "does_not_exist.md" not in joined
    assert home_user not in joined


def test_doc_links_commonmark_fences_first_def_parens_and_indexing(tmp_path: Path) -> None:
    _seed_valid_repo(tmp_path)
    (tmp_path / "doc(1).md").write_text("# Paren doc\n", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text(
        "# Ok\n\n"
        "~~~~md\n~~~\n[ignored](still_inside_4_tilde.md)\n~~~\n~~~~\n"
        "Valid [paren](doc(1).md), URL https://example.com/home/page, and indexing a[0][1].\n"
        '[titled](gone_titled.md "Title") and [deep](absent(a(b)).md).\n'
        "[dup]: missing_first.md\n"
        "[dup]: AGENTS.md\n"
        "Also /Users/alice without slash.\n",
        encoding="utf-8",
    )
    issues = _load_script("check_doc_links").run_link_checks(tmp_path)
    joined = "\n".join(issues)
    assert joined.count("broken_relative_link") == 3
    assert "machine_local_home_path" in joined
    assert "broken_reference_link" not in joined
    assert "still_inside_4_tilde.md" not in joined
    assert "doc(1).md" not in joined


def test_rejects_oversize_source_and_empty_source_tree(tmp_path: Path) -> None:
    _seed_valid_repo(tmp_path)
    (tmp_path / "src/demo/mod.py").write_text("x = 1\n" * 305, encoding="utf-8")
    repo_mod = _load_script("check_repo_rules")
    issues = repo_mod.run_checks(tmp_path, "loc", max_loc=300)
    assert any("305 lines (limit 300)" in item for item in issues)
    (tmp_path / "src/demo/mod.py").unlink()
    empty_issues = repo_mod.run_checks(tmp_path, "loc", max_loc=300)
    assert any("no production source files found" in item for item in empty_issues)


def test_detects_ast_id_drift_and_orphan_snapshot(tmp_path: Path) -> None:
    _seed_valid_repo(tmp_path)
    (tmp_path / "rule-tests/py_rule_demo-test.yml").write_text(
        "id: wrong_id\nvalid:\n  - a\ninvalid:\n  - b\n", encoding="utf-8"
    )
    (tmp_path / "rule-tests/__snapshots__/orphan-snapshot.yml").write_text(
        "id: orphan\nsnapshots:\n  x:\n    labels: []\n", encoding="utf-8"
    )
    (tmp_path / "rules/python/stray.yaml").write_text("id: stray\n", encoding="utf-8")
    issues = _load_script("check_ast_rules").run_ast_checks(tmp_path)
    assert any("YAML 'id' must equal 'py_rule_demo'" in item for item in issues)
    assert any("stem sets differ" in item for item in issues)
    assert any("use '.yml' extension" in item for item in issues)


def test_check_diff_handles_spaces_dash_deletions_base_and_option_ref(tmp_path: Path) -> None:
    git = shutil.which("git")
    assert git is not None
    _ = subprocess.run([git, "init", "-q"], cwd=tmp_path, check=True)
    _ = subprocess.run([git, "config", "user.email", "t@example.com"], cwd=tmp_path, check=True)
    _ = subprocess.run([git, "config", "user.name", "Test"], cwd=tmp_path, check=True)
    gone = tmp_path / "sgconfig.yml"
    gone.write_text("ruleDirs: [rules]\n", encoding="utf-8")
    _ = subprocess.run([git, "add", "sgconfig.yml"], cwd=tmp_path, check=True)
    _ = subprocess.run([git, "commit", "-q", "-m", "init"], cwd=tmp_path, check=True)
    gone.unlink()
    (tmp_path / "space name.py").write_text("y = 2\n", encoding="utf-8")
    (tmp_path / "-dash.py").write_text("z = 3\n", encoding="utf-8")
    diff_mod = _load_script("check_diff")

    existing, touched, err = diff_mod.collect_changed_paths(tmp_path, None)
    assert err is None
    assert existing == ("-dash.py", "space name.py")
    assert touched == ("-dash.py", "sgconfig.yml", "space name.py")

    ex_b, touch_b, err_b = diff_mod.collect_changed_paths(tmp_path, "HEAD")
    assert err_b is None
    assert ex_b == ("-dash.py", "space name.py")
    assert "sgconfig.yml" in touch_b

    ex_bad, touch_bad, err_bad = diff_mod.collect_changed_paths(tmp_path, "--output=pwn")
    assert ex_bad is None
    assert touch_bad is None
    assert err_bad is not None


def test_check_diff_tool_dispatch_handles_literal_paths_and_conftest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    diff_mod = _load_script("check_diff")
    (tmp_path / "tests").mkdir()
    tricky = tmp_path / "tests/test it's.py"
    tricky.write_text("def test_ok(): pass\n", encoding="utf-8")
    captured: list[tuple[str, ...]] = []

    def _capture_run(argv: list[str], *, cwd: Path) -> int:
        _ = cwd
        captured.append(tuple(argv))
        return 0

    monkeypatch.setattr(diff_mod, "_run_cmd", _capture_run)
    monkeypatch.setenv("MAKE_FILES", "tests/test it's.py")
    monkeypatch.setenv("MAKE_PYTEST_ARGS", "-k ok")
    rc = diff_mod._dispatch_make_tool(tmp_path, "pytest-prop", ("uv", "run", "--frozen"))
    assert rc == 0
    assert captured == [
        (
            "uv",
            "run",
            "--frozen",
            "pytest",
            "-m",
            "property",
            "--fail-on-skip",
            "-q",
            "-k",
            "ok",
            "--",
            "./tests/test it's.py",
        )
    ]

    captured.clear()
    monkeypatch.setenv("MAKE_FILES", "@at_test.py::test_ok")
    monkeypatch.setenv("MAKE_PYTEST_ARGS", "")
    assert diff_mod._dispatch_make_tool(tmp_path, "pytest-fast", ("uv", "run", "--frozen")) == 0
    assert captured[0][-2:] == ("--", "./@at_test.py::test_ok")

    captured.clear()
    monkeypatch.setattr(diff_mod.shutil, "which", lambda name: f"/usr/bin/{name}")
    rc_rust = diff_mod._run_rust_checks(
        tmp_path,
        ("rust/agent-gen-hooks-rs/crates/hook-policy/src/lib.rs",),
        ("uv", "run", "--frozen"),
    )
    assert rc_rust == 0
    assert len(captured) == 3
    assert "fmt" in captured[0]
    assert "clippy" in captured[1]
    assert "scripts/run_cargo_deny.py" in captured[2]


@pytest.mark.property
@given(lines=st.integers(min_value=1, max_value=320))
def test_loc_threshold_property(tmp_path_factory: pytest.TempPathFactory, lines: int) -> None:
    root = tmp_path_factory.mktemp("loc")
    (root / "src").mkdir()
    (root / "src/a.py").write_text("x = 1\n" * lines, encoding="utf-8")
    issues = _load_script("check_repo_rules").run_checks(root, "loc", max_loc=300)
    assert bool(issues) is (lines > 300)


def test_live_checkout_rules_json_cli_and_safepath(capsys: pytest.CaptureFixture[str]) -> None:
    if not (REPO_ROOT / ".agents/rules").is_dir():
        assert not (REPO_ROOT / ".git").exists()
        return
    for script, extra in (
        ("check_repo_rules", ["--check", "loc"]),
        ("check_doc_links", []),
        ("check_ast_rules", []),
    ):
        mod = _load_script(script)
        assert mod.main([*extra, "--root", str(REPO_ROOT), "--format", "json"]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["ok"] is True
    env = {**os.environ, "PYTHONSAFEPATH": "1"}
    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts/check_repo_rules.py"), "--check", "loc"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_make_help_catalog_parity_and_validation(tmp_path: Path) -> None:
    cat = _load_script("check_make_catalog")
    if (REPO_ROOT / "make/targets.yaml").is_file():
        assert cat.validate_catalog(REPO_ROOT) == ()
    (tmp_path / "make").mkdir()
    (tmp_path / "Makefile").write_text(
        "ALL_TARGETS := help lint\nhelp:\n\t@true\n", encoding="utf-8"
    )
    (tmp_path / "make/targets.yaml").write_text(
        "schema_version: make-targets/v1\n"
        "groups:\n  - id: g\n    title: G\n  - id: no_title\n"
        "targets:\n  help:\n    group: g\n    summary: s\n    mutates: [bad]\n"
        "    when_to_use: w\n    do_not_use_when: d\n    steps: [a]\n"
        "    exit_codes: ['0: ok']\n    examples: [make help]\n"
        "  true:\n    group: g\n",
        encoding="utf-8",
    )
    issues = cat.validate_catalog(tmp_path)
    assert any("parity mismatch" in i for i in issues)
    assert any("ALL_TARGETS without concrete rules" in i for i in issues)
    assert any("non-empty string 'id' and 'title'" in i for i in issues)
    assert any("invalid target name" in i for i in issues)
    assert any("invalid group or mutates" in i for i in issues)
