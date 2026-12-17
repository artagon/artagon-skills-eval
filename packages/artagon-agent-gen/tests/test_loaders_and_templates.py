"""Tests for v2 YAML, Markdown frontmatter, Python DSL loaders, Jinja2 sandbox, and JSON Schema."""

from __future__ import annotations

from pathlib import Path

import jsonschema
import pytest

from artagon_agent_gen import (
    Capabilities,
    DomainError,
    ExitCode,
    HarnessId,
    agent,
    agent_bundle,
)
from artagon_agent_gen.shell.loaders.agents import load_agent_bundle
from artagon_agent_gen.shell.loaders.mcp import strict_yaml_loads
from artagon_agent_gen.shell.targets.compiler import compile_bundle
from artagon_agent_gen.shell.targets.schema import export_agent_schema


def test_strict_yaml_rejects_duplicates_non_string_keys_and_crlf() -> None:
    with pytest.raises(DomainError) as exc_dup:
        strict_yaml_loads("a: 1\na: 2\n")
    assert exc_dup.value.exit_code is ExitCode.VALIDATION

    with pytest.raises(DomainError) as exc_non_str:
        strict_yaml_loads("123: value\n")
    assert exc_non_str.value.exit_code is ExitCode.VALIDATION

    with pytest.raises(DomainError, match="CR/CRLF"):
        strict_yaml_loads("a: 1\r\n")


def test_yaml_bundle_loader_and_single_agent_yaml(tmp_path: Path) -> None:
    yaml_file = tmp_path / "agents.yaml"
    yaml_file.write_text(
        """schema_version: agent-gen/v2
name: sample-bundle
agents:
  - slug: kb-researcher
    description: Read-only researcher over local markdown docs.
    policy:
      kind: read_only
    capabilities:
      - kind: file_read
      - kind: mcp_tool
        server: qmd
        tool_or_glob: query
        access: read
    targets: [claude, antigravity, copilot, codex]
    body:
      kind: template
      template: |
        # {{ agent.slug }}

        Use {{ mcp_tool('qmd', 'query') }} and {{ skill_ref('qmd-setup') }}.
""",
        encoding="utf-8",
    )
    loaded = load_agent_bundle(yaml_file)
    assert loaded.name == "sample-bundle"
    assert len(loaded.agents) == 1
    res = compile_bundle(loaded)
    by_target = {a.target: a.content.decode("utf-8") for a in res.artifacts}
    assert "`mcp__qmd__query`" in by_target[HarnessId.CLAUDE]
    assert "`qmd/query`" in by_target[HarnessId.COPILOT]
    assert "MCP `query`" in by_target[HarnessId.ANTIGRAVITY]
    assert "`$qmd-setup`" in by_target[HarnessId.CODEX]
    assert "`qmd-setup`" in by_target[HarnessId.CLAUDE]


def test_markdown_frontmatter_template_loader(tmp_path: Path) -> None:
    md_file = tmp_path / "docs-scout.agent-template.md"
    md_file.write_text(
        """---
slug: docs-scout
description: Read-only documentation scout.
policy:
  kind: read_only
capabilities:
  - kind: file_read
  - kind: file_glob
targets: [claude, copilot]
template_vars:
  domain: architecture
---

# {{ agent.slug }}

Inspect {{ vars.domain }} docs on target `{{ target }}`.
""",
        encoding="utf-8",
    )
    loaded = load_agent_bundle(md_file)
    assert loaded.name == "docs-scout"
    res = compile_bundle(loaded)
    by_path = {str(a.rel_path): a.content.decode("utf-8") for a in res.artifacts}
    assert "Inspect architecture docs on target `claude`." in by_path["claude/agents/docs-scout.md"]
    assert (
        "Inspect architecture docs on target `copilot`."
        in by_path["com.github.copilot/agents/docs-scout.agent.md"]
    )


def test_python_dsl_loader_requires_opt_in_and_refuses_symlinks(tmp_path: Path) -> None:
    dsl_file = tmp_path / "spec.py"
    dsl_file.write_text(
        """from artagon_agent_gen import Capabilities, HarnessId, agent, agent_bundle

def build_bundle():
    a = (
        agent("code-auditor", "Read-only security auditor.")
        .with_capabilities(Capabilities.read_only_fs())
        .with_sections(("Scope", "Audit without editing files."), title="Code Auditor")
        .with_targets(HarnessId.CLAUDE, HarnessId.ANTIGRAVITY)
    )
    return agent_bundle("audit-kit", a)
""",
        encoding="utf-8",
    )
    # Fail closed without trust_python_dsl=True
    with pytest.raises(DomainError) as exc_trust:
        load_agent_bundle(f"{dsl_file}:build_bundle", project_root=tmp_path)
    assert exc_trust.value.exit_code is ExitCode.TRUST_DENIED

    loaded = load_agent_bundle(
        f"{dsl_file}:build_bundle",
        project_root=tmp_path,
        trust_python_dsl=True,
    )
    assert loaded.name == "audit-kit"
    assert loaded.agents[0].slug == "code-auditor"

    link = tmp_path / "link.py"
    link.symlink_to(dsl_file)
    with pytest.raises(DomainError) as exc_sym:
        load_agent_bundle(
            f"{link}:build_bundle",
            project_root=tmp_path,
            trust_python_dsl=True,
        )
    assert exc_sym.value.exit_code is ExitCode.PATH_SAFETY


def test_jinja_catches_undeclared_variable_in_untaken_branch() -> None:
    spec = (
        agent("typo-agent", "Agent with untaken branch typo.")
        .with_template("{% if target == 'nonexistent' %}{{ typo_var }}{% endif %}\nHello world.\n")
        .with_targets(HarnessId.CLAUDE)
        .build()
    )
    b = agent_bundle("typo-bundle", spec)
    with pytest.raises(DomainError, match=r"undeclared variable") as exc_info:
        compile_bundle(b)
    assert exc_info.value.exit_code is ExitCode.VALIDATION


def test_jinja_sandbox_blocks_dunder_escape() -> None:
    spec = (
        agent("escape-agent", "Agent attempting sandbox escape.")
        .with_template("{{ ''.__class__.__mro__ }}\n")
        .with_targets(HarnessId.CLAUDE)
        .build()
    )
    with pytest.raises(DomainError) as exc_info:
        compile_bundle(agent_bundle("escape-bundle", spec))
    assert exc_info.value.exit_code is ExitCode.VALIDATION


def test_exported_json_schema_matches_pydantic_validation() -> None:
    bundle_schema = export_agent_schema("bundle")
    agent_schema = export_agent_schema("agent")
    harnesses_schema = export_agent_schema("harnesses")
    jsonschema.Draft202012Validator.check_schema(bundle_schema)
    jsonschema.Draft202012Validator.check_schema(agent_schema)
    jsonschema.Draft202012Validator.check_schema(harnesses_schema)

    sample = agent_bundle(
        "schema-test",
        agent("scout", "Read-only scout.")
        .with_capabilities(Capabilities.read_only_fs())
        .with_markdown("Inspect files without editing.")
        .with_targets(HarnessId.CLAUDE, HarnessId.ANTIGRAVITY),
    )
    payload = sample.model_dump(mode="json", by_alias=True)
    jsonschema.validate(instance=payload, schema=bundle_schema)

    bad_payload = {**payload, "unexpected_key": True}
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance=bad_payload, schema=bundle_schema)
