"""Comprehensive WP5 tests: Bounded Jinja2 sandbox, FileRoleBody, 5-domain DSL builders & worker."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import cast

import pytest
from pydantic import ValidationError

from artagon_agent_gen.domain.agents.body import FileRoleBody, MarkdownRoleBody, TemplateRoleBody
from artagon_agent_gen.domain.agents.capabilities import FileRead, FileWrite
from artagon_agent_gen.domain.agents.policies import FullWritePolicy, ReadOnlyPolicy
from artagon_agent_gen.domain.agents.spec import AgentBundle
from artagon_agent_gen.domain.agents.targets.claude import ClaudeStandaloneConfig
from artagon_agent_gen.domain.agents.targets.codex import CodexTargetConfig
from artagon_agent_gen.domain.collections import pmap_from
from artagon_agent_gen.domain.dsl_builders import (
    define_agent,
    define_bundle,
    define_hook_bundle,
    define_mcp_bundle,
    define_plugin_bundle,
    define_skill_bundle,
    extend_agent,
    with_overrides,
)
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.hooks.events import CanonicalHookEvent, CoreHookEvent
from artagon_agent_gen.domain.hooks.models import CommandHook, HookRule
from artagon_agent_gen.domain.hooks.trust import mint_operator_trust_context
from artagon_agent_gen.domain.mcp.servers import StdioMcpServer
from artagon_agent_gen.domain.primitives import RawKebabSlug, RawSafeRelPath
from artagon_agent_gen.domain.result import Error, Ok
from artagon_agent_gen.domain.skills.frontmatter import SkillFrontmatterSpec
from artagon_agent_gen.domain.skills.template import SkillTemplate
from artagon_agent_gen.domain.templates.plugins import PluginManifestSpec
from artagon_agent_gen.shell.fs_result import ResultFilesystemAdapter
from artagon_agent_gen.shell.jinja import (
    MAX_OUTPUT_BYTES,
    StrictJinjaTemplateAdapter,
)
from artagon_agent_gen.shell.loaders.python_dsl import load_python_dsl_for_domain
from artagon_agent_gen.shell.loaders.spec_ref import (
    load_spec_ref,
    load_spec_ref_agents,
    load_spec_ref_hooks,
    load_spec_ref_mcp,
    load_spec_ref_plugins,
    load_spec_ref_skills,
    parse_spec_ref,
)
from artagon_agent_gen.shell.skills._common import render_skill_body
from artagon_agent_gen.shell.targets._body import render_role_body, resolve_file_role_body
from artagon_agent_gen.shell.targets.cursor import CursorEmitter, CursorTargetConfig
from artagon_agent_gen.shell.templates._common import render_role_document_body

# ---------------------------------------------------------------------------
# 1. Hardened BoundedSandboxedEnvironment & StrictJinjaTemplateAdapter
# ---------------------------------------------------------------------------


def test_jinja_allows_safe_filters_range_and_read_root_dict_partials(tmp_path: Path) -> None:
    partials_dir = tmp_path / "partials"
    partials_dir.mkdir()
    (partials_dir / "header.j2").write_text("# {{ title | upper }}\n", encoding="utf-8")

    fs = ResultFilesystemAdapter()
    opened = fs.open_read_root(partials_dir)
    assert isinstance(opened, Ok)
    read_root = opened.ok
    try:
        adapter_res = StrictJinjaTemplateAdapter.from_read_root_partials(
            read_root,
            fs,
            (RawSafeRelPath("header.j2"),),
        )
    finally:
        fs.close_root(read_root)
    assert isinstance(adapter_res, Ok)
    adapter = adapter_res.ok

    tpl = (
        "{% include 'header.j2' %}\n"
        "Items: {{ items | sort | join(', ') }}\n"
        "Count: {{ range(601) | length }}\n"
    )
    rendered = adapter.render_rich(tpl, {"title": "hello", "items": ["b", "a"]})
    assert "# HELLO" in rendered
    assert "Items: a, b" in rendered
    assert "Count: 601" in rendered


@pytest.mark.parametrize(
    "bomb_template",
    [
        "{{ debug() }}",
        "{{ lipsum() }}",
        "{{ cycler('a', 'b') }}",
        "{{ namespace(x=1) }}",
        "{{ 'x' | format }}",
        "{{ name | attr('__class__') }}",
        "{{ '{}'.format(name) }}",
        "{% include 'nonexistent.j2' %}",
        "{{ 'x' * 1000000000 }}",
        "{{ 10 ** 10000000 }}",
        "{{ '%10000000s' % 'x' }}",
        "{% set a = 'x' * 600000 %}{% set b = a ~ a %}{{ b }}",
        (
            "{% macro dbl(s, n) %}{% if n <= 0 %}{{ s }}"
            "{% else %}{{ dbl(s ~ s, n - 1) }}{% endif %}{% endmacro %}{{ dbl('a', 25) }}"
        ),
        (
            "{% set cap %}{% for _ in range(5000) %}"
            "{{ 'abcdefghij' * 100 }}{% endfor %}{% endset %}{{ cap }}"
        ),
        "{% for i in range(500) %}{% for j in range(500) %}{{ i }}{% endfor %}{% endfor %}",
        "{% for i in range(10001) %}{{ i }}{% endfor %}",
        "{% if true %}" * 70 + "ok" + "{% endif %}" * 70,
        "{% macro r(n) %}{{ r(n + 1) }}{% endmacro %}{{ r(0) }}",
        "{% for _ in range(2000) %}{{ 'a' * 1000 }}{% endfor %}",
    ],
)
def test_jinja_sandbox_blocks_all_bombs_and_unsafe_constructs(bomb_template: str) -> None:
    adapter = StrictJinjaTemplateAdapter()
    with pytest.raises(DomainError) as exc_info:
        adapter.render_rich(bomb_template, {"name": "demo"})
    assert exc_info.value.exit_code is ExitCode.VALIDATION
    assert exc_info.value.reason_code is ReasonCode.TEMPLATE_RENDER_ERROR


def test_jinja_reports_undeclared_vars_and_syntax_line_without_leaking_in_message() -> None:
    adapter = StrictJinjaTemplateAdapter()

    with pytest.raises(DomainError) as undef_exc:
        adapter.render("Hello {{ secret_var_name }}!", {"other": "ok"})
    assert undef_exc.value.exit_code is ExitCode.VALIDATION
    assert undef_exc.value.reason_code is ReasonCode.TEMPLATE_RENDER_ERROR
    assert "secret_var_name" not in str(undef_exc.value)
    details = undef_exc.value.to_dict()["details"]
    assert isinstance(details, dict)
    assert details.get("undeclared_vars") == ["secret_var_name"]

    with pytest.raises(DomainError) as syn_exc:
        adapter.render("line1\nline2\n{% if unclosed\n", {})
    assert syn_exc.value.exit_code is ExitCode.VALIDATION
    assert syn_exc.value.reason_code is ReasonCode.TEMPLATE_RENDER_ERROR
    syn_details = syn_exc.value.to_dict()["details"]
    assert isinstance(syn_details, dict)
    assert syn_details.get("line") == 3
    assert MAX_OUTPUT_BYTES == 1_048_576


def test_jinja_bombs_exit_cleanly_under_posix_rlimit_subprocess() -> None:
    """Subprocess regression proving bombs exit 2/template_render_error under RLIMIT_CPU/AS."""
    probe_script = """
import json, resource, sys
from artagon_agent_gen.domain.errors import DomainError
from artagon_agent_gen.shell.jinja import StrictJinjaTemplateAdapter

def clamp(res_id, limit):
    try:
        _, hard = resource.getrlimit(res_id)
        eff = limit if hard == resource.RLIM_INFINITY else min(limit, hard)
        resource.setrlimit(res_id, (eff, eff))
    except (OSError, ValueError):
        pass

clamp(resource.RLIMIT_CPU, 2)
if sys.platform.startswith("linux"):
    clamp(resource.RLIMIT_AS, 192 * 1024 * 1024)

adapter = StrictJinjaTemplateAdapter()
bombs = [
    "{{ 'x' * 1000000000 }}",
    "{{ 10 ** 10000000 }}",
    "{% macro dbl(s, n) %}{% if n <= 0 %}{{ s }}{% else %}{{ dbl(s ~ s, n - 1) }}{% endif %}{% endmacro %}{{ dbl('a', 25) }}",
    "{% for i in range(500) %}{% for j in range(500) %}{{ i }}{% endfor %}{% endfor %}",
]
results = []
for tpl in bombs:
    try:
        adapter.render_rich(tpl, {})
        results.append({"ok": True})
    except DomainError as exc:
        results.append({"exit_code": int(exc.exit_code), "reason_code": str(exc.reason_code)})
print(json.dumps(results))
"""
    proc = subprocess.run(
        [sys.executable, "-P", "-I", "-B", "-c", probe_script],
        capture_output=True,
        text=True,
        timeout=5.0,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    results = cast("list[dict[str, object]]", json.loads(proc.stdout))
    assert len(results) == 4
    for entry in results:
        assert entry == {"exit_code": 2, "reason_code": "template_render_error"}


# ---------------------------------------------------------------------------
# 2. FileRoleBody (`kind: "file"`) loaded strictly via ReadRoot
# ---------------------------------------------------------------------------


def test_file_role_body_validation_and_confined_read_root_resolution(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        FileRoleBody(kind="file", path=RawSafeRelPath("../escape.md"))
    with pytest.raises(ValidationError):
        FileRoleBody(kind="file", path=RawSafeRelPath("/etc/passwd"))
    with pytest.raises(ValidationError):
        FileRoleBody.model_validate({"kind": "file", "path": "prompts/a.md", "template": "yes"})

    proj = tmp_path / "proj"
    (proj / "prompts").mkdir(parents=True)
    (proj / "prompts" / "plain.md").write_text("# Plain Role\n\nBe thorough.\n", encoding="utf-8")
    (proj / "prompts" / "tpl.j2").write_text(
        "# {{ role }}\n\nTarget: {{ target }}\n", encoding="utf-8"
    )
    (proj / "prompts" / "crlf.md").write_bytes(b"# Bad\r\nCRLF\r\n")
    outside = tmp_path / "outside.md"
    outside.write_text("# Outside\n", encoding="utf-8")
    (proj / "prompts" / "link.md").symlink_to(outside)

    fs = ResultFilesystemAdapter()
    opened = fs.open_read_root(proj)
    assert isinstance(opened, Ok)
    read_root = opened.ok
    try:
        plain_body = FileRoleBody(kind="file", path=RawSafeRelPath("prompts/plain.md"))
        plain_res = resolve_file_role_body(plain_body, read_root=read_root, fs=fs)
        assert isinstance(plain_res, Ok)
        assert isinstance(plain_res.ok, MarkdownRoleBody)
        assert "Be thorough." in plain_res.ok.markdown

        tpl_body = FileRoleBody(
            kind="file",
            path=RawSafeRelPath("prompts/tpl.j2"),
            template=True,
            template_vars=pmap_from({"role": "Architect"}),
        )
        tpl_res = resolve_file_role_body(tpl_body, read_root=read_root, fs=fs)
        assert isinstance(tpl_res, Ok)
        assert isinstance(tpl_res.ok, TemplateRoleBody)

        missing_res = resolve_file_role_body(
            FileRoleBody(kind="file", path=RawSafeRelPath("prompts/missing.md")),
            read_root=read_root,
            fs=fs,
        )
        assert isinstance(missing_res, Error)
        assert missing_res.error.exit_code is ExitCode.IO_CONFIG

        sym_res = resolve_file_role_body(
            FileRoleBody(kind="file", path=RawSafeRelPath("prompts/link.md")),
            read_root=read_root,
            fs=fs,
        )
        assert isinstance(sym_res, Error)
        assert sym_res.error.exit_code is ExitCode.PATH_SAFETY

        crlf_res = resolve_file_role_body(
            FileRoleBody(kind="file", path=RawSafeRelPath("prompts/crlf.md")),
            read_root=read_root,
            fs=fs,
        )
        assert isinstance(crlf_res, Error)
        assert crlf_res.error.exit_code is ExitCode.VALIDATION
    finally:
        fs.close_root(read_root)

    # Unresolved FileRoleBody fails closed across all renderers
    unresolved = FileRoleBody(kind="file", path=RawSafeRelPath("prompts/plain.md"))
    tpl_adapter = StrictJinjaTemplateAdapter()
    ag = define_agent(
        "file-ag", "Agent with file body.", body=unresolved, targets=(HarnessId.CLAUDE,)
    )
    with pytest.raises(DomainError) as e1:
        render_role_body(ag, HarnessId.CLAUDE, (), templates=tpl_adapter)
    assert e1.value.exit_code is ExitCode.IO_CONFIG

    skill_tpl = SkillTemplate(
        frontmatter=SkillFrontmatterSpec(name="demo-skill", description="Demo skill."),
        body=unresolved,
    )
    with pytest.raises(DomainError) as e2:
        render_skill_body(skill_tpl, HarnessId.CLAUDE, templates=tpl_adapter)
    assert e2.value.exit_code is ExitCode.IO_CONFIG

    with pytest.raises(DomainError) as e3:
        render_role_document_body(
            unresolved,
            slug="demo",
            description="Desc",
            target=HarnessId.CLAUDE,
            templates=tpl_adapter,
        )
    assert e3.value.exit_code is ExitCode.IO_CONFIG

    with pytest.raises(DomainError) as e4:
        CursorEmitter().emit(ag, CursorTargetConfig(), templates=tpl_adapter)
    assert e4.value.exit_code is ExitCode.IO_CONFIG


# ---------------------------------------------------------------------------
# 3. Typed 5-domain DSL builders (`domain/dsl_builders.py`)
# ---------------------------------------------------------------------------


def test_all_8_typed_dsl_builders_construct_and_evolve_immutably() -> None:
    base = define_agent(
        "reviewer",
        "Reviews code safely.",
        body="# Reviewer\n\nCheck invariants.",
        policy=ReadOnlyPolicy(kind="read_only"),
        capabilities=(FileRead(kind="file_read"),),
        skills=("code-review",),
        targets=(HarnessId.CLAUDE,),
    )
    extended = extend_agent(
        base,
        slug="writer-reviewer",
        policy=FullWritePolicy(kind="full_write"),
        extra_capabilities=(FileWrite(kind="file_write"),),
        extra_skills=("code-review", "security-audit"),
    )
    assert str(extended.slug) == "writer-reviewer"
    assert [str(s) for s in extended.skills] == ["code-review", "security-audit"]
    assert len(extended.capabilities) == 2

    overridden = with_overrides(
        extended,
        claude=ClaudeStandaloneConfig(scope="project", model="sonnet"),
        codex=CodexTargetConfig(scope="project", model="gpt-5"),
    )
    assert HarnessId.CODEX in overridden.targets
    assert overridden.overrides.claude is not None
    assert overridden.overrides.codex is not None

    bundle = define_bundle("kit", [base, overridden], description="Two agents.")
    assert len(bundle.agents) == 2

    mcp_bundle = define_mcp_bundle(
        scope="project",
        providers=(HarnessId.CLAUDE,),
        servers={"demo": StdioMcpServer(transport="stdio", command="npx", args=("-y", "demo"))},
    )
    assert len(mcp_bundle.servers) == 1

    hook_bundle = define_hook_bundle(
        "guard-hooks",
        [
            HookRule(
                id=RawKebabSlug("block-rm"),
                event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.PRE_TOOL_USE),
                handler=CommandHook(kind="command", command="echo ok"),
            )
        ],
    )
    assert len(hook_bundle.rules) == 1

    skill_bundle = define_skill_bundle(
        "skill-kit",
        [
            SkillTemplate(
                frontmatter=SkillFrontmatterSpec(
                    name="demo-skill",
                    description="Reusable demo skill.",
                ),
                body=MarkdownRoleBody(kind="markdown", markdown="# Demo Skill\n"),
            )
        ],
    )
    assert len(skill_bundle.skills) == 1

    plugin_bundle = define_plugin_bundle(
        manifest=PluginManifestSpec(
            name=RawKebabSlug("demo-plugin"),
            version="1.0.0",
            description="Sample plugin bundle.",
        ),
        hooks=(hook_bundle,),
    )
    assert str(plugin_bundle.manifest.name) == "demo-plugin"


# ---------------------------------------------------------------------------
# 4. Isolated subprocess 5-domain Python DSL & SpecRef loader
# ---------------------------------------------------------------------------


def _write_mode_safe_dsl(path: Path, source: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    os.chmod(path.parent, 0o700)
    os.chmod(path, 0o600)
    return path


def test_isolated_python_dsl_runs_across_all_5_domains_with_scrubbed_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AG_HOST_CANARY_SECRET", "top-secret-canary-value")
    proj = tmp_path / "proj"
    proj.mkdir(mode=0o700)
    os.chmod(proj, 0o700)
    (proj / "prompts").mkdir(mode=0o700)
    (proj / "prompts" / "role.md").write_text("# From Confined File\n\nBody.\n", encoding="utf-8")

    # 1. Agents (env scrub verification, noisy print(), and FileRoleBody resolution)
    agents_py = _write_mode_safe_dsl(
        proj / "agents_spec.py",
        """import os
from artagon_agent_gen.domain.agents.body import FileRoleBody
from artagon_agent_gen.domain.dsl_builders import define_agent, define_bundle
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.primitives import RawSafeRelPath

def build_custom():
    assert "AG_HOST_CANARY_SECRET" not in os.environ
    print("noisy stdout from user dsl must not corrupt IPC")
    ag = define_agent(
        "file-backed",
        "Agent with confined file body.",
        body=FileRoleBody(kind="file", path=RawSafeRelPath("prompts/role.md")),
        targets=(HarnessId.CLAUDE,),
    )
    return define_bundle("dsl-agents", [ag])
""",
    )
    trust_ctx = mint_operator_trust_context(trust_dynamic_dsl=True)
    ag_res = load_spec_ref_agents(f"{agents_py}:build_custom", project_root=proj, trust=trust_ctx)
    assert isinstance(ag_res, Ok), ag_res
    loaded_ag = ag_res.ok
    assert str(loaded_ag.spec.name) == "dsl-agents"
    assert isinstance(loaded_ag.spec.agents[0].body, MarkdownRoleBody)
    assert "From Confined File" in loaded_ag.spec.agents[0].body.markdown

    # 2. MCP domain
    mcp_py = _write_mode_safe_dsl(
        proj / "mcp_spec.py",
        """from artagon_agent_gen.domain.dsl_builders import define_mcp_bundle
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.mcp.servers import StdioMcpServer

def build_mcp():
    return define_mcp_bundle(
        scope="project",
        providers=(HarnessId.CLAUDE,),
        servers={"qmd": StdioMcpServer(transport="stdio", command="qmd", args=("mcp",))},
    )
""",
    )
    mcp_res = load_spec_ref_mcp(mcp_py, project_root=proj, trust_python_dsl=True)
    assert isinstance(mcp_res, Ok), mcp_res
    assert "qmd" in {str(k) for k in mcp_res.ok.spec.servers}

    # 3. Hooks domain
    hooks_py = _write_mode_safe_dsl(
        proj / "hooks_spec.py",
        """from artagon_agent_gen.domain.dsl_builders import define_hook_bundle
from artagon_agent_gen.domain.hooks.events import CanonicalHookEvent, CoreHookEvent
from artagon_agent_gen.domain.hooks.models import CommandHook, HookRule
from artagon_agent_gen.domain.primitives import RawKebabSlug

def build_hooks():
    return define_hook_bundle(
        "dsl-hooks",
        [
            HookRule(
                id=RawKebabSlug("audit-echo"),
                event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.PRE_TOOL_USE),
                handler=CommandHook(kind="command", command="echo ok"),
            )
        ],
    )
""",
    )
    hooks_res = load_spec_ref_hooks(hooks_py, project_root=proj, trust_python_dsl=True)
    assert isinstance(hooks_res, Ok), hooks_res
    assert str(hooks_res.ok.spec.name) == "dsl-hooks"

    # 4. Skills domain
    skills_py = _write_mode_safe_dsl(
        proj / "skills_spec.py",
        """from artagon_agent_gen.domain.agents.body import MarkdownRoleBody
from artagon_agent_gen.domain.dsl_builders import define_skill_bundle
from artagon_agent_gen.domain.skills.frontmatter import SkillFrontmatterSpec
from artagon_agent_gen.domain.skills.template import SkillTemplate

def build_skills():
    return define_skill_bundle(
        "dsl-skills",
        [
            SkillTemplate(
                frontmatter=SkillFrontmatterSpec(
                    name="dsl-skill",
                    description="Skill emitted by Python DSL.",
                ),
                body=MarkdownRoleBody(kind="markdown", markdown="# DSL Skill\\n"),
            )
        ],
    )
""",
    )
    skills_res = load_spec_ref_skills(skills_py, project_root=proj, trust_python_dsl=True)
    assert isinstance(skills_res, Ok), skills_res
    assert str(skills_res.ok.spec.name) == "dsl-skills"

    # 5. Plugins domain via unified load_spec_ref
    plugins_py = _write_mode_safe_dsl(
        proj / "plugins_spec.py",
        """from artagon_agent_gen.domain.dsl_builders import define_plugin_bundle
from artagon_agent_gen.domain.primitives import RawKebabSlug
from artagon_agent_gen.domain.templates.plugins import PluginManifestSpec

def build_plugin():
    return define_plugin_bundle(
        manifest=PluginManifestSpec(
            name=RawKebabSlug("dsl-plugin"),
            version="1.2.3",
            description="Plugin built from Python DSL.",
        )
    )
""",
    )
    plug_res = load_spec_ref(
        plugins_py,
        domain="plugins",
        project_root=proj,
        trust_python_dsl=True,
    )
    assert isinstance(plug_res, Ok), plug_res
    assert str(plug_res.ok.ref.path) == str(plugins_py)
    plug_typed = load_spec_ref_plugins(plugins_py, project_root=proj, trust_python_dsl=True)
    assert isinstance(plug_typed, Ok)
    assert str(plug_typed.ok.spec.manifest.name) == "dsl-plugin"


def test_python_dsl_trust_gate_pre_open_and_worker_resource_bounds(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir(mode=0o700)
    os.chmod(proj, 0o700)

    # Pre-open trust check refuses even a nonexistent .py file with exit 6/dsl_trust_required
    untrusted = load_spec_ref_agents(proj / "missing.py", project_root=proj, trust_python_dsl=False)
    assert isinstance(untrusted, Error)
    assert untrusted.error.exit_code is ExitCode.TRUST_DENIED
    assert untrusted.error.reason_code is ReasonCode.DSL_TRUST_REQUIRED

    # Infinite loop hits wall timeout / CPU limit -> ExitCode.POLICY (3)
    loop_py = _write_mode_safe_dsl(
        proj / "infinite.py",
        "def build_bundle():\n    while True:\n        pass\n",
    )
    loop_res = load_python_dsl_for_domain(
        loop_py,
        domain="agents",
        model_cls=AgentBundle,
        project_root=proj,
        trust_python_dsl=True,
        timeout_sec=0.8,
    )
    assert isinstance(loop_res, Error)
    assert loop_res.error.exit_code is ExitCode.POLICY
    assert loop_res.error.reason_code is ReasonCode.POLICY_VIOLATION

    # MemoryError inside worker -> ExitCode.POLICY (3)
    oom_py = _write_mode_safe_dsl(
        proj / "oom.py",
        "def build_bundle():\n    raise MemoryError('simulated')\n",
    )
    oom_res = load_python_dsl_for_domain(
        oom_py,
        domain="agents",
        model_cls=AgentBundle,
        project_root=proj,
        trust_python_dsl=True,
    )
    assert isinstance(oom_res, Error)
    assert oom_res.error.exit_code is ExitCode.POLICY
    assert oom_res.error.reason_code is ReasonCode.POLICY_VIOLATION

    # Syntax error reports file/line/column in details
    syn_py = _write_mode_safe_dsl(proj / "syntax.py", "def broken(:\n    pass\n")
    syn_res = load_python_dsl_for_domain(
        syn_py,
        domain="agents",
        model_cls=AgentBundle,
        project_root=proj,
        trust_python_dsl=True,
    )
    assert isinstance(syn_res, Error)
    assert syn_res.error.exit_code is ExitCode.VALIDATION
    assert syn_res.error.reason_code is ReasonCode.SCHEMA_PARSE_ERROR
    syn_details = syn_res.error.to_dict()["details"]
    assert isinstance(syn_details, dict)
    assert syn_details.get("file") == "syntax.py"
    assert syn_details.get("line") == 1


def test_spec_ref_loads_declarative_yaml_with_file_role_body_and_rejects_nul(
    tmp_path: Path,
) -> None:
    nul_res = parse_spec_ref("bad\x00spec.yaml")
    assert isinstance(nul_res, Error)
    assert nul_res.error.exit_code is ExitCode.PATH_SAFETY

    proj = tmp_path / "yaml-proj"
    (proj / "prompts").mkdir(parents=True)
    (proj / "prompts" / "body.md").write_text(
        "# Declarative File Body\n\nSafe.\n", encoding="utf-8"
    )
    spec_yaml = proj / "agents.yaml"
    spec_yaml.write_text(
        """schema_version: agent-gen/v2
name: yaml-file-kit
agents:
  - slug: doc-agent
    description: Uses a confined file body from YAML.
    policy:
      kind: read_only
    targets: [claude]
    body:
      kind: file
      path: prompts/body.md
""",
        encoding="utf-8",
    )

    loaded = load_spec_ref_agents(spec_yaml, project_root=proj)
    assert isinstance(loaded, Ok), loaded
    assert str(loaded.ok.spec.name) == "yaml-file-kit"
    assert isinstance(loaded.ok.spec.agents[0].body, MarkdownRoleBody)
    assert "Declarative File Body" in loaded.ok.spec.agents[0].body.markdown
