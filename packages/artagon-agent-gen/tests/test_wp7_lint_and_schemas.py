"""Comprehensive WP7 tests: AST Markdown links, resilient skill scans, lint CLI, SARIF, and 31 schemas."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from artagon_agent_gen.cli import main as cli_main
from artagon_agent_gen.domain.errors import ExitCode
from artagon_agent_gen.domain.lint import (
    SARIF_SCHEMA_URI,
    SARIF_VERSION,
    LinkGraph,
    LintSeverity,
    apply_safe_formatting_fixes,
    gfm_heading_slug,
    index_markdown_document,
    scan_text_formatting,
)
from artagon_agent_gen.domain.result import Error, Ok
from artagon_agent_gen.domain.skills.diagnostics import SkillComplianceProfile
from artagon_agent_gen.shell.lint.provider_schemas import (
    EXPECTED_PROVIDER_SCHEMA_COUNT,
    load_provider_schema_catalog,
)
from artagon_agent_gen.shell.skills.validator import validate_skill_dir

TESTS_DIR = Path(__file__).resolve().parent
PACKAGE_ROOT = TESTS_DIR.parent
QMD_PLUGIN_DIR = TESTS_DIR / "fixtures" / "upstream" / "qmd_plugin"
PACKAGED_SCHEMAS_DIR = PACKAGE_ROOT / "src" / "artagon_agent_gen" / "data" / "schemas" / "providers"


# ---------------------------------------------------------------------------
# 1. Markdown AST indexer, GFM slugger, and LinkGraph
# ---------------------------------------------------------------------------


def test_gfm_heading_slug_handles_punctuation_spaces_and_unicode() -> None:
    assert gfm_heading_slug("Quick Start: API v2.1!") == "quick-start-api-v21"
    assert gfm_heading_slug("Café & Résumé — Guide") == "café--résumé--guide"
    assert gfm_heading_slug("snake_case Heading") == "snake_case-heading"
    assert gfm_heading_slug("!!!") == ""


def test_markdown_ast_ignores_code_spans_fences_and_indented_code() -> None:
    md = "\n".join(
        [
            "# Demo Skill",
            "",
            "Inline code pseudo-link `[ghost](references/nonexistent.md)` is ignored.",
            "",
            "```markdown",
            "Fenced [ghost2](references/missing-fenced.md) is ignored.",
            "```",
            "",
            "~~~md",
            "Tilde fenced [ghost3](references/missing-tilde.md) is ignored.",
            "~~~",
            "",
            "    Indented [ghost4](references/missing-indented.md) is ignored.",
            "",
            "Real link: [Real Guide](references/guide.md#usage-1)",
            "",
        ]
    )
    doc = index_markdown_document(md, rel_path="SKILL.md")
    assert len(doc.links) == 1
    link = doc.links[0]
    assert link.raw_href == "references/guide.md#usage-1"
    assert link.target_path == "references/guide.md"
    assert link.anchor == "usage-1"
    assert link.span.line == 15
    assert link.span.column >= 1
    assert doc.broken_refs == ()


def test_markdown_ast_resolves_and_flags_reference_links_with_exact_spans() -> None:
    md = "\n".join(
        [
            "# Title",
            "",
            "Valid full: [Guide][guide-ref]",
            "Valid collapsed: [guide-ref][]",
            "Broken full: [Missing][no-such-ref]",
            "Broken collapsed: [ghost-ref][]",
            "Broken shortcut: [orphan-label]",
            "Not a broken ref inside code: `[ignored-ref]`",
            "",
            "[guide-ref]: references/guide.md#install",
            "",
        ]
    )
    doc = index_markdown_document(md, rel_path="SKILL.md")
    hrefs = [link.raw_href for link in doc.links]
    assert hrefs == ["references/guide.md#install", "references/guide.md#install"]
    broken = {(item.label, item.span.line) for item in doc.broken_refs}
    assert ("no-such-ref", 5) in broken
    assert ("ghost-ref", 6) in broken
    assert ("orphan-label", 7) in broken
    assert all(item.label != "ignored-ref" for item in doc.broken_refs)


def test_link_graph_validates_anchors_duplicates_escapes_and_depth() -> None:
    skill_md = "\n".join(
        [
            "# Overview",
            "## Usage",
            "## Usage",
            "",
            "- [Good self](#usage-1)",
            "- [Bad self](#does-not-exist)",
            "- [Good cross](references/a.md#deep-dive)",
            "- [Percent decoded](references/my%20doc.md)",
            "- [Missing target](references/missing.md)",
            "- [Escape root](../secret.md)",
            "- [Abs path](/etc/passwd)",
            "- [External](https://example.com/docs)",
            "- [Broken ref][nope]",
            "",
        ]
    )
    ref_a = "# Ref A\n## Deep Dive\nSee [Two Hop](b.md).\n"
    ref_b = "# Ref B\nLeaf.\n"
    ref_space = "# My Doc\nContent.\n"
    indexed = (
        index_markdown_document(skill_md, rel_path="SKILL.md"),
        index_markdown_document(ref_a, rel_path="references/a.md"),
        index_markdown_document(ref_b, rel_path="references/b.md"),
        index_markdown_document(ref_space, rel_path="references/my doc.md"),
    )
    graph = LinkGraph.from_docs(indexed)
    max_depth, findings = graph.evaluate(entry_path="SKILL.md", check_all_docs=True)
    assert max_depth >= 2
    rule_ids = {f.rule_id for f in findings}
    assert "AG-LINK-001" in rule_ids  # missing target
    assert "AG-LINK-002" in rule_ids  # missing self anchor
    assert "AG-LINK-003" in rule_ids  # ../secret.md + /etc/passwd
    assert "AG-LINK-004" in rule_ids  # 2-hop a.md -> b.md
    assert "AG-LINK-005" in rule_ids  # broken ref [nope]
    messages = " ".join(f.message for f in findings)
    assert "my doc.md" not in messages
    assert "my%20doc.md" not in messages
    assert "example.com" not in messages
    assert "#usage-1" not in messages
    assert "#deep-dive" not in messages
    # Default anchor_missing severity is WARNING
    anchor_findings = [f for f in findings if f.rule_id == "AG-LINK-002"]
    assert anchor_findings
    assert all(f.severity is LintSeverity.WARNING for f in anchor_findings)


# ---------------------------------------------------------------------------
# 2. Frontmatter-resilient skill security scans (Glassworm + secrets + links)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("bad_skill_text", "expected_fm_code"),
    [
        (
            "---\nname: [unterminated\n---\n# Body\n",
            "frontmatter_yaml_invalid",
        ),
        (
            "# Missing frontmatter delimiters altogether\n",
            "frontmatter_invalid",
        ),
        (
            "---\n- not-a-mapping\n---\n# Body\n",
            "frontmatter_not_mapping",
        ),
    ],
)
def test_skill_validator_always_runs_security_and_link_scans_on_broken_frontmatter(
    tmp_path: Path,
    bad_skill_text: str,
    expected_fm_code: str,
) -> None:
    skill_dir = tmp_path / "broken-skill"
    skill_dir.mkdir()
    poison_body = (
        bad_skill_text
        + "Hidden tag: \U000e0001 and bidi \u202e override.\n"
        + "Leak: sk-ant-api03-1234567890abcdefghijklmnopqrstuvwx\n"
        + "Broken link: [Guide](references/does-not-exist.md)\n"
    )
    (skill_dir / "SKILL.md").write_text(poison_body, encoding="utf-8")
    (skill_dir / ".env").write_text("SECRET=1\n", encoding="utf-8")

    report = validate_skill_dir(skill_dir, profile=SkillComplianceProfile.PORTABLE)
    codes = {d.code for d in report.diagnostics}
    assert expected_fm_code in codes
    assert "hidden_unicode_critical" in codes
    assert "possible_secret" in codes
    assert "forbidden_path_component" in codes
    assert "link_missing" in codes
    assert report.ok is False


def test_skill_validator_scans_raw_yaml_comments_for_glassworm(tmp_path: Path) -> None:
    skill_dir = tmp_path / "yaml-comment-glassworm"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(
        "---\n"
        "name: yaml-comment-glassworm\n"
        "# sneaky comment \U000e0001\n"
        "description: Valid frontmatter with hidden tag in YAML comment.\n"
        "---\n"
        "# Clean Body\n",
        encoding="utf-8",
    )
    report = validate_skill_dir(skill_dir, profile=SkillComplianceProfile.PORTABLE)
    codes = [d.code for d in report.diagnostics]
    assert "hidden_unicode_critical" in codes
    assert report.ok is False


# ---------------------------------------------------------------------------
# 3. Safe mechanical --fix (CRLF -> LF, trailing whitespace) via WriteRoot CAS
# ---------------------------------------------------------------------------


def test_formatting_scanner_and_safe_fix_are_idempotent_and_refuse_symlinks(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    raw = "# Title   \r\nLine two\t \r\nClean line\n"
    findings = scan_text_formatting(raw, path="doc.md")
    assert {f.rule_id for f in findings} == {"AG-FMT-001", "AG-FMT-002"}
    fixed_text, applied = apply_safe_formatting_fixes(raw)
    assert set(applied) == {"AG-FMT-001", "AG-FMT-002"}
    assert fixed_text == "# Title\nLine two\nClean line\n"
    assert apply_safe_formatting_fixes(fixed_text) == (fixed_text, ())

    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    target = docs_dir / "notes.md"
    target.write_bytes(b"# Notes  \r\nBody line\t\r\n")

    rc1 = cli_main(["lint", str(docs_dir), "--fix", "--format", "json"])
    assert rc1 == int(ExitCode.OK)
    out1 = json.loads(capsys.readouterr().out)
    assert out1["ok"] is True
    assert {item["rule_id"] for item in out1["fixes"]} == {"AG-FMT-001", "AG-FMT-002"}
    assert target.read_bytes() == b"# Notes\nBody line\n"

    # Second run is completely idempotent
    rc2 = cli_main(["lint", str(docs_dir), "--fix", "--format", "json"])
    assert rc2 == int(ExitCode.OK)
    out2 = json.loads(capsys.readouterr().out)
    assert out2["fixes"] == []

    # Direct symlink target is refused with ExitCode.PATH_SAFETY (4)
    outside = tmp_path / "outside.md"
    outside.write_bytes(b"dirty  \r\n")
    link = tmp_path / "symlink.md"
    link.symlink_to(outside)
    rc_sym = cli_main(["lint", str(link), "--fix", "--format", "json"])
    assert rc_sym == int(ExitCode.PATH_SAFETY)
    sym_out = json.loads(capsys.readouterr().out)
    assert sym_out["ok"] is False
    assert outside.read_bytes() == b"dirty  \r\n"


# ---------------------------------------------------------------------------
# 4. Unified `agent-gen lint` CLI: policies, formats (text/JSON/SARIF), safety
# ---------------------------------------------------------------------------


def test_lint_cli_rule_selectors_strict_links_allow_and_fail_on(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tree = tmp_path / "docs"
    tree.mkdir()
    (tree / "guide.md").write_text(
        "# Guide\n\n- [Missing](nope.md)\n- [Bad Anchor](#no-heading)\n",
        encoding="utf-8",
    )

    # Default: AG-LINK-001 is ERROR -> exit 2
    rc_default = cli_main(["lint", str(tree), "--format", "json"])
    assert rc_default == int(ExitCode.VALIDATION)
    data = json.loads(capsys.readouterr().out)
    rule_ids = {f["rule_id"] for f in data["findings"]}
    assert {"AG-LINK-001", "AG-LINK-002"}.issubset(rule_ids)

    # --strict-links --allow link-missing: suppresses AG-LINK-001, promotes AG-LINK-002 to ERROR
    rc_strict = cli_main(
        ["lint", str(tree), "--strict-links", "--allow", "link-missing", "--format", "json"]
    )
    assert rc_strict == int(ExitCode.VALIDATION)
    strict_data = json.loads(capsys.readouterr().out)
    strict_ids = [f["rule_id"] for f in strict_data["findings"]]
    assert "AG-LINK-001" not in strict_ids
    assert "AG-LINK-002" in strict_ids
    assert strict_data["error_count"] >= 1

    # --ignore link-missing with --fail-on error passes (only WARNING left)
    rc_warn_ok = cli_main(["lint", str(tree), "--ignore", "AG-LINK-001", "--format", "json"])
    assert rc_warn_ok == int(ExitCode.OK)
    _ = capsys.readouterr()

    # Same with --fail-on warning fails with exit 2
    rc_warn_fail = cli_main(
        ["lint", str(tree), "--ignore", "AG-LINK-001", "--fail-on", "warning", "--format", "json"]
    )
    assert rc_warn_fail == int(ExitCode.VALIDATION)
    _ = capsys.readouterr()

    # Unknown selector fails cleanly with exit 2
    rc_bad_sel = cli_main(["lint", str(tree), "--select", "nonexistent-rule", "--format", "json"])
    assert rc_bad_sel == int(ExitCode.VALIDATION)
    bad_out = json.loads(capsys.readouterr().out)
    assert bad_out["ok"] is False


def test_lint_cli_sarif_json_and_terminal_safe_text_outputs(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tree = tmp_path / "md-tree"
    tree.mkdir()
    (tree / "evil.md").write_text(
        "# Title\n\nHidden \U000e0001 and bidi \u202e plus [Broken](missing.md)\n",
        encoding="utf-8",
    )

    # 1. SARIF 2.1.0 output (pure ASCII JSON via dumps_terminal_safe_json)
    rc_sarif = cli_main(["lint", str(tree), "--format", "sarif"])
    assert rc_sarif == int(ExitCode.VALIDATION)
    raw_sarif = capsys.readouterr().out
    assert raw_sarif.isascii()
    sarif = json.loads(raw_sarif)
    assert sarif["$schema"] == SARIF_SCHEMA_URI
    assert sarif["version"] == SARIF_VERSION
    assert len(sarif["runs"]) == 1
    run = sarif["runs"][0]
    assert run["tool"]["driver"]["name"] == "artagon-agent-gen"
    assert len(run["tool"]["driver"]["rules"]) >= 1
    results = run["results"]
    assert {r["ruleId"] for r in results} >= {"AG-UNI-001", "AG-LINK-001"}
    first_loc = results[0]["locations"][0]["physicalLocation"]
    assert first_loc["artifactLocation"]["uri"].endswith("evil.md")
    assert first_loc["region"]["startLine"] >= 1
    assert first_loc["region"]["startColumn"] >= 1

    # 2. Text output must be sanitized against terminal injection
    rc_text = cli_main(["lint", str(tree), "--format", "text"])
    assert rc_text == int(ExitCode.VALIDATION)
    raw_text = capsys.readouterr().out
    assert "\x1b" not in raw_text
    assert "\u202e" not in raw_text
    assert "\U000e0001" not in raw_text
    assert "AG-LINK-001" in raw_text


# ---------------------------------------------------------------------------
# 5. Offline packaged 31/31 provider schemas, artifact matching & tamper checks
# ---------------------------------------------------------------------------


def test_lint_provider_schemas_verifies_all_31_packaged_schemas_offline(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = cli_main(["lint", "--provider-schemas", "--format", "json"])
    assert rc == int(ExitCode.OK)
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is True
    assert data["schemas_verified"] == EXPECTED_PROVIDER_SCHEMA_COUNT == 31
    assert data["findings"] == []


def test_lint_provider_schemas_validates_valid_and_invalid_artifacts(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_root = tmp_path / "sample-plugin"
    (plugin_root / ".claude-plugin").mkdir(parents=True)
    (plugin_root / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"version": 12345, "unknown_extra_field_xyz": True}) + "\n",
        encoding="utf-8",
    )
    (plugin_root / "claude" / "agents").mkdir(parents=True)
    (plugin_root / "claude" / "agents" / "reviewer.md").write_text(
        "---\nname: reviewer\ndescription: Clean read-only code reviewer.\n---\n# Reviewer\n",
        encoding="utf-8",
    )

    rc = cli_main(["lint", str(plugin_root), "--provider-schemas", "--format", "json"])
    assert rc == int(ExitCode.VALIDATION)
    data = json.loads(capsys.readouterr().out)
    assert data["schemas_verified"] == 31
    schema_findings = [f for f in data["findings"] if f["rule_id"] == "AG-SCHEMA-001"]
    assert len(schema_findings) >= 1
    assert any("plugin.json" in f["path"] for f in schema_findings)


def test_provider_schema_provenance_detects_tampered_schema_offline(tmp_path: Path) -> None:
    copied = tmp_path / "providers"
    shutil.copytree(PACKAGED_SCHEMAS_DIR, copied)
    clean_res = load_provider_schema_catalog(copied)
    assert isinstance(clean_res, Ok)
    assert clean_res.ok.schema_count == 31

    target_schema = next(p for p in sorted(copied.rglob("*.json")) if p.name != "PROVENANCE.json")
    target_schema.write_text(target_schema.read_text(encoding="utf-8") + "\n ", encoding="utf-8")

    tampered_res = load_provider_schema_catalog(copied)
    assert isinstance(tampered_res, Error)
    assert tampered_res.error.exit_code is ExitCode.VALIDATION
    assert "SHA-256" in str(tampered_res.error) or "provenance" in str(tampered_res.error).lower()


def test_lint_real_artagon_qmd_plugin_smoke_with_provider_schemas_and_sarif(
    capsys: pytest.CaptureFixture[str],
) -> None:
    if not QMD_PLUGIN_DIR.is_dir():
        pytest.fail(f"Expected real plugin fixture at {QMD_PLUGIN_DIR}")
    rc = cli_main(["lint", str(QMD_PLUGIN_DIR), "--provider-schemas", "--format", "sarif"])
    raw = capsys.readouterr().out
    assert raw.isascii()
    sarif = json.loads(raw)
    assert sarif["version"] == SARIF_VERSION
    assert rc in (int(ExitCode.OK), int(ExitCode.VALIDATION))
    rule_ids = {r["ruleId"] for r in sarif["runs"][0]["results"]}
    assert "AG-SCHEMA-002" not in rule_ids


def test_lint_cli_missing_target_returns_io_config_error(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    missing = tmp_path / "does-not-exist"
    rc = cli_main(["lint", str(missing), "--format", "json"])
    assert rc == int(ExitCode.IO_CONFIG)
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert os.environ.get("AGENT_GEN_NEVER_SET") is None
