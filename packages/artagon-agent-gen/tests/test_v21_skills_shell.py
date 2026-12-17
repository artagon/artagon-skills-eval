"""Comprehensive Wave 2A shell, schema, security, archive, APM, loader, and CLI tests."""

from __future__ import annotations

import base64
import gzip
import io
import json
import os
import re
import stat
import struct
import tarfile
import unicodedata
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import cast

import jsonschema
import pytest
import yaml
from typer.testing import CliRunner

import artagon_agent_gen.shell.skills as shell_skills_pkg
from artagon_agent_gen.cli.commands.skills import skills_app
from artagon_agent_gen.domain.agents.body import (
    MarkdownRoleBody,
    RoleSection,
    StructuredRoleBody,
    TemplateRoleBody,
)
from artagon_agent_gen.domain.collections import pmap_from
from artagon_agent_gen.domain.config.drift import DriftKind
from artagon_agent_gen.domain.config.scope import ProjectScope
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.hooks.events import CanonicalHookEvent, CoreHookEvent
from artagon_agent_gen.domain.hooks.models import (
    AgentHook,
    CommandHook,
    HookRule,
    HttpHook,
    PromptHook,
)
from artagon_agent_gen.domain.hooks.trust import mint_operator_trust_context
from artagon_agent_gen.domain.primitives import (
    RawAgentSlug,
    RawEnvVarName,
    RawKebabSlug,
    RawMcpArgStr,
    RawMcpCommandStr,
    RawMcpHeaderName,
    RawPortableSkillName,
    RawSafeRelPath,
    RawSha256Hex,
    RawSpecSkillName,
)
from artagon_agent_gen.domain.security.secrets import EnvRefValue
from artagon_agent_gen.domain.skills import (
    ApmDependencies,
    ApmLockDependency,
    ApmManifest,
    ClaudeSkillExtension,
    CopilotSkillExtension,
    DiagnosticSeverity,
    KimiSkillExtension,
    OpenAiSkillDependencies,
    OpenAiSkillInterface,
    OpenAiSkillPolicy,
    OpenAiSkillSidecar,
    OpenAiSkillToolDep,
    SkillBundle,
    SkillComplianceProfile,
    SkillFrontmatterSpec,
    SkillResourceFile,
    SkillTemplate,
    SpdxSkillLicense,
)
from artagon_agent_gen.shell.fs import DirFdFilesystemAdapter
from artagon_agent_gen.shell.loaders.skills import (
    load_apm_exports,
    load_apm_lockfile,
    load_apm_manifest,
    load_skill_bundle,
    load_skill_bundle_from_root,
    load_skill_template,
)
from artagon_agent_gen.shell.skills import (
    ArchiveEntry,
    SkillSchemaScope,
    build_apm_exports_manifest,
    build_apm_lockfile_v4,
    check_skill_bundle,
    compile_skill_bundle,
    compute_export_record,
    compute_framed_file_sha256,
    compute_framed_tree_sha256,
    emit_apm_exports,
    emit_apm_lockfile,
    emit_apm_manifest,
    emit_skill_for_harness,
    export_skill_schema,
    pack_skill_archive,
    pack_skill_artifacts,
    pack_skill_dir,
    pack_skill_entries,
    render_skill_schema,
    unpack_skill_archive,
    validate_skill_dir,
    validate_skill_root,
    write_skill_bundle,
)
from artagon_agent_gen.shell.skills._archive_checks import (
    BoundedGzipReader,
    validate_archive_member_path,
)
from artagon_agent_gen.shell.skills._cli_helpers import parse_archive_format, parse_skill_targets
from artagon_agent_gen.shell.skills._common import make_skill_text_artifact
from artagon_agent_gen.shims.parsing import split_frontmatter

from ._support.fakes.filesystem import InMemoryFilesystemFake

TESTS_DIR = Path(__file__).resolve().parent
PACKAGE_ROOT = TESTS_DIR.parent
SCHEMAS_DIR = PACKAGE_ROOT / "src" / "artagon_agent_gen" / "data" / "schemas" / "providers"
REAL_PLUGIN_DIR = TESTS_DIR / "fixtures" / "upstream" / "agent_skill_plugin"
REAL_SKILL_DIR = REAL_PLUGIN_DIR / "skills" / "artagon-agent-skill"
ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
RUNNER = CliRunner()


def _load_schema(rel_path: str) -> dict[str, object]:
    raw = json.loads((SCHEMAS_DIR / rel_path).read_text(encoding="utf-8"))
    return cast("dict[str, object]", raw)


def _validate_against_schema(instance: object, schema_rel: str) -> None:
    schema = _load_schema(schema_rel)
    validator = jsonschema.Draft202012Validator(schema)
    validator.validate(instance)


def _parse_emitted_frontmatter(raw_bytes: bytes) -> dict[str, object]:
    text = raw_bytes.decode("utf-8")
    assert "\r" not in text
    fm_text, _ = split_frontmatter(text)
    loaded = yaml.safe_load(fm_text)
    assert isinstance(loaded, dict)
    return cast("dict[str, object]", loaded)


def _sample_hook_rules() -> tuple[HookRule, ...]:
    return (
        HookRule(
            event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.PRE_TOOL_USE),
            matcher="Bash",
            handler=CommandHook(
                kind="command",
                command=RawMcpCommandStr("scripts/guard.sh"),
                args=(RawMcpArgStr("--strict"),),
                cwd=RawSafeRelPath("scripts"),
                env=pmap_from(
                    {
                        RawEnvVarName("GUARD_MODE"): EnvRefValue(
                            kind="env_ref", env_var=RawEnvVarName("GUARD_MODE")
                        )
                    }
                ),
                statusMessage="Checking shell command",
                once=True,
                **{"async": False},
            ),
            fail_closed=True,
            timeout_sec=15,
        ),
        HookRule(
            event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.POST_TOOL_USE),
            matcher="Write",
            handler=HttpHook(
                kind="http",
                url="https://hooks.example.test/audit",
                headers=pmap_from(
                    {
                        RawMcpHeaderName("X-Api-Key"): EnvRefValue(
                            kind="env_ref",
                            env_var=RawEnvVarName("AUDIT_TOKEN"),
                        )
                    }
                ),
                allowedEnvVars=(RawEnvVarName("AUDIT_TOKEN"),),
                statusMessage="Auditing file write",
            ),
            timeout_sec=10,
        ),
        HookRule(
            event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.STOP),
            handler=PromptHook(
                kind="prompt",
                prompt="Confirm all checks completed cleanly.",
                statusMessage="Reviewing completion",
            ),
            timeout_sec=20,
        ),
        HookRule(
            event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.SESSION_START),
            handler=AgentHook(
                kind="agent",
                prompt="Load workspace context.",
                agent=RawAgentSlug("reviewer"),
                statusMessage="Bootstrapping reviewer",
            ),
        ),
    )


def _rich_skill_template(
    *,
    with_hooks: bool = False,
    with_background: bool = False,
    kimi_map_args: bool = False,
    targets: tuple[HarnessId, ...] = (),
) -> SkillTemplate:
    png_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
    kimi_args = (
        pmap_from({"target": "file path", "strict": True}) if kimi_map_args else ("target", "mode")
    )
    return SkillTemplate(
        frontmatter=SkillFrontmatterSpec(
            name=RawSpecSkillName("code-review-helper"),
            description=(
                "Use when reviewing code changes for security and regressions. "
                "Do not use for prose documentation edits."
            ),
            license=SpdxSkillLicense(kind="spdx", spdx_id="MIT"),
            compatibility="Requires Python 3.12+ and git.",
            metadata=pmap_from({"owner": "artagon", "version": "1.0.0"}),
            allowed_tools=("Read", "Grep", "Glob"),
        ),
        body=StructuredRoleBody(
            kind="structured",
            title="Code Review Helper",
            intro="Follow [checklist](references/checklist.md) and run scripts/check.sh.",
            sections=(
                RoleSection(
                    heading="Steps",
                    level=2,
                    content="1. Inspect diff.\n2. Verify tests.",
                ),
            ),
        ),
        sidecar=OpenAiSkillSidecar(
            interface=OpenAiSkillInterface(
                display_name="Code Review Helper",
                short_description="Structured code review workflow",
                icon_small="./assets/icon.png",
                icon_large="./assets/icon.png",
                brand_color="#2563EB",
                default_prompt="Review the staged diff.",
            ),
            policy=OpenAiSkillPolicy(allow_implicit_invocation=False),
            dependencies=OpenAiSkillDependencies(
                tools=(
                    OpenAiSkillToolDep(
                        type="mcp",
                        value="github",
                        description="GitHub PR inspection",
                        transport="streamable_http",
                        url="https://mcp.example.test/github",
                    ),
                )
            ),
        ),
        claude_ext=ClaudeSkillExtension.model_validate(
            {
                "when_to_use": "Trigger on pull request reviews.",
                "argument-hint": "<pr-number>",
                "arguments": ("pr-number",),
                "disable-model-invocation": False,
                "user-invocable": True,
                "disallowed-tools": ("WebFetch",),
                "model": "claude-sonnet-4-6",
                "effort": "high",
                "context": "fork",
                "agent": "reviewer",
                "background": True if with_background else None,
                "hooks": _sample_hook_rules() if with_hooks else (),
                "paths": ("src/**",),
                "shell": "bash",
            }
        ),
        copilot_ext=CopilotSkillExtension(
            argument_hint="<branch>",
            allowed_tools=("read", "search"),
            user_invocable=True,
            disable_model_invocation=False,
        ),
        kimi_ext=KimiSkillExtension(
            type="prompt",
            when_to_use="Use on Kimi code reviews.",
            disable_model_invocation=False,
            arguments=kimi_args,
        ),
        resources=(
            SkillResourceFile(
                rel_path=RawSafeRelPath("references/checklist.md"),
                category="reference",
                content="# Checklist\n\n- Check inputs.\n",
            ),
            SkillResourceFile(
                rel_path=RawSafeRelPath("scripts/check.sh"),
                category="script",
                content="#!/usr/bin/env bash\nset -euo pipefail\necho ok\n",
                executable=True,
            ),
            SkillResourceFile(
                rel_path=RawSafeRelPath("scripts/helper.py"),
                category="script",
                content="def ok() -> bool:\n    return True\n",
                executable=False,
            ),
            SkillResourceFile(
                rel_path=RawSafeRelPath("assets/icon.png"),
                category="asset",
                bytes_b64=base64.b64encode(png_bytes).decode("ascii"),
                executable=True,
            ),
        ),
        targets=targets,
    )


def _write_clean_skill_dir(skill_dir: Path, *, name: str | None = None) -> None:
    skill_name = skill_dir.name if name is None else name
    (skill_dir / "references").mkdir(parents=True, exist_ok=True)
    (skill_dir / "scripts").mkdir(parents=True, exist_ok=True)
    (skill_dir / "assets").mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        "---\n"
        f"name: {skill_name}\n"
        "description: Use when testing confined skill validation. Do not use for production.\n"
        "license: MIT\n"
        "metadata:\n"
        "  owner: artagon\n"
        '  verified: "2026-11-29"\n'
        "---\n\n"
        "# Sample Skill\n\n"
        "See [guide](references/guide.md) for details.\n",
        encoding="utf-8",
    )
    (skill_dir / "references" / "guide.md").write_text(
        "# Guide\n\nClean content.\n", encoding="utf-8"
    )
    script_path = skill_dir / "scripts" / "run.sh"
    script_path.write_text("#!/usr/bin/env bash\necho ok\n", encoding="utf-8")
    script_path.chmod(0o755)
    (skill_dir / "assets" / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x01\xff")


class _SimpleFlatTemplateAdapter:
    def render(self, template: str, variables: Mapping[str, str]) -> str:
        out = template
        for key, val in variables.items():
            out = out.replace(f"{{{{{key}}}}}", val)
        return out


# ---------------------------------------------------------------------------
# 1. Actual emitted-bytes schema validation across ALL 6 vendored schemas
# ---------------------------------------------------------------------------


def test_emitted_bytes_validate_against_all_six_vendored_schemas() -> None:
    template = _rich_skill_template(with_hooks=True, with_background=True)
    trust = mint_operator_trust_context(trust_bundled_hooks=True)

    # 1. Antigravity & Agent Skills -> antigravity/agent-skill-frontmatter.spec-derived.schema.json
    for harness in (HarnessId.ANTIGRAVITY, HarnessId.AGENT_SKILLS):
        portable_tpl = _rich_skill_template(with_hooks=False)
        res = emit_skill_for_harness(portable_tpl, harness=harness)
        skill_md = next(art for art in res.artifacts if str(art.rel_path).endswith("/SKILL.md"))
        fm = _parse_emitted_frontmatter(skill_md.content)
        assert set(fm) <= {
            "name",
            "description",
            "license",
            "compatibility",
            "metadata",
            "allowed-tools",
        }
        _validate_against_schema(fm, "antigravity/agent-skill-frontmatter.spec-derived.schema.json")

    # 2. Claude Code -> claude/skill-frontmatter.derived.schema.json (strict 19-key closed!)
    claude_res = emit_skill_for_harness(
        template,
        harness=HarnessId.CLAUDE,
        trust=trust,
        bundle_name=RawKebabSlug("demo-bundle"),
    )
    claude_md = next(art for art in claude_res.artifacts if str(art.rel_path).endswith("/SKILL.md"))
    claude_fm = _parse_emitted_frontmatter(claude_md.content)
    assert "background" not in claude_fm
    assert any("background" in w for w in claude_res.warnings)
    assert "hooks" in claude_fm
    _validate_against_schema(claude_fm, "claude/skill-frontmatter.derived.schema.json")

    # 3 & 4. Codex SKILL.md + agents/openai.yaml -> codex schemas
    codex_res = emit_skill_for_harness(template, harness=HarnessId.CODEX)
    codex_md = next(art for art in codex_res.artifacts if str(art.rel_path).endswith("/SKILL.md"))
    codex_sidecar = next(
        art for art in codex_res.artifacts if str(art.rel_path).endswith("/agents/openai.yaml")
    )
    codex_fm = _parse_emitted_frontmatter(codex_md.content)
    _validate_against_schema(codex_fm, "codex/skill-frontmatter.derived.schema.json")
    _validate_against_schema(
        codex_fm, "antigravity/agent-skill-frontmatter.spec-derived.schema.json"
    )
    sidecar_data = yaml.safe_load(codex_sidecar.content.decode("utf-8"))
    _validate_against_schema(sidecar_data, "codex/openai-skill-metadata.derived.schema.json")

    # 5. Copilot -> copilot/skill-frontmatter.derived.schema.json
    copilot_res = emit_skill_for_harness(template, harness=HarnessId.COPILOT)
    copilot_md = next(
        art for art in copilot_res.artifacts if str(art.rel_path).endswith("/SKILL.md")
    )
    copilot_fm = _parse_emitted_frontmatter(copilot_md.content)
    assert copilot_fm["argument-hint"] == "<branch>"
    assert copilot_fm["allowed-tools"] == ["read", "search"]
    _validate_against_schema(copilot_fm, "copilot/skill-frontmatter.derived.schema.json")

    # 6. Kimi (both sequence and mapping arguments) -> kimi/skill-frontmatter.derived.schema.json
    for map_args in (False, True):
        kimi_tpl = _rich_skill_template(kimi_map_args=map_args)
        kimi_res = emit_skill_for_harness(kimi_tpl, harness=HarnessId.KIMI)
        kimi_md = next(art for art in kimi_res.artifacts if str(art.rel_path).endswith("/SKILL.md"))
        kimi_fm = _parse_emitted_frontmatter(kimi_md.content)
        assert kimi_fm["whenToUse"] == "Use on Kimi code reviews."
        _validate_against_schema(kimi_fm, "kimi/skill-frontmatter.derived.schema.json")


def test_emitter_resource_modes_template_bodies_and_fail_closed_gates() -> None:
    tpl = _rich_skill_template(with_hooks=True)
    # Default trust denies Claude skill hooks (ExitCode.TRUST_DENIED = 6).
    with pytest.raises(DomainError) as exc_info:
        _ = emit_skill_for_harness(tpl, harness=HarnessId.CLAUDE)
    assert exc_info.value.exit_code is ExitCode.TRUST_DENIED
    assert exc_info.value.reason_code is ReasonCode.HOOK_TRUST_REQUIRED

    # Pinned SHA-256 allowlist authorizes Claude skill hooks cleanly.
    sha = RawSha256Hex("c" * 64)
    allow_trust = mint_operator_trust_context(
        hook_allowlist=pmap_from({RawKebabSlug("demo-bundle"): sha})
    )
    ok_claude = emit_skill_for_harness(
        tpl,
        harness=HarnessId.CLAUDE,
        trust=allow_trust,
        bundle_name=RawKebabSlug("demo-bundle"),
        bundle_sha256=sha,
    )
    by_rel = {str(art.rel_path): art for art in ok_claude.artifacts}
    assert by_rel["claude/skills/code-review-helper/scripts/check.sh"].mode == 0o755
    assert by_rel["claude/skills/code-review-helper/scripts/helper.py"].mode == 0o644
    assert by_rel["claude/skills/code-review-helper/assets/icon.png"].mode == 0o644
    assert by_rel["claude/skills/code-review-helper/references/checklist.md"].mode == 0o644
    assert by_rel["claude/skills/code-review-helper/assets/icon.png"].content.startswith(b"\x89PNG")

    # Portable AGENT_SKILLS forbids hooks UNCONDITIONALLY even when trust_bundled_hooks=True!
    with pytest.raises(DomainError) as portable_err:
        _ = emit_skill_for_harness(
            tpl,
            harness=HarnessId.AGENT_SKILLS,
            trust=mint_operator_trust_context(trust_bundled_hooks=True),
        )
    assert portable_err.value.exit_code is ExitCode.POLICY
    assert portable_err.value.reason_code is ReasonCode.PORTABLE_HOOKS_FORBIDDEN

    # Unsupported harness (NTM) rejected.
    with pytest.raises(DomainError) as ntm_err:
        _ = emit_skill_for_harness(_rich_skill_template(), harness=HarnessId.NTM)
    assert ntm_err.value.exit_code is ExitCode.POLICY

    # Forbidden resource path rejected on emission.
    bad_res_tpl = SkillTemplate(
        frontmatter=SkillFrontmatterSpec(
            name=RawSpecSkillName("bad-res"),
            description="Skill with forbidden resource.",
        ),
        body=MarkdownRoleBody(kind="markdown", markdown="# Body"),
        resources=(
            SkillResourceFile(
                rel_path=RawSafeRelPath(".env"),
                category="asset",
                content="SECRET=1\n",
            ),
        ),
    )
    with pytest.raises(DomainError) as bad_res_err:
        _ = emit_skill_for_harness(bad_res_tpl, harness=HarnessId.AGENT_SKILLS)
    assert bad_res_err.value.exit_code is ExitCode.POLICY

    # TemplateRoleBody works with both StrictJinjaTemplateAdapter and plain flat TemplatePort.
    jinja_tpl = SkillTemplate(
        frontmatter=SkillFrontmatterSpec(
            name=RawSpecSkillName("templated-skill"),
            description="Templated skill body.",
        ),
        body=TemplateRoleBody(
            kind="template",
            template="# {{skill.name}} for {{target}} ({{mode}})",
            template_vars=pmap_from({"mode": "strict"}),
        ),
    )
    rendered = emit_skill_for_harness(jinja_tpl, harness=HarnessId.GEMINI)
    assert b"# templated-skill for gemini (strict)" in rendered.artifacts[0].content

    flat_tpl = SkillTemplate(
        frontmatter=SkillFrontmatterSpec(
            name=RawSpecSkillName("flat-skill"),
            description="Flat template body.",
        ),
        body=TemplateRoleBody(
            kind="template",
            template="Run {{skill_name}} on {{target}}",
        ),
    )
    flat_rendered = emit_skill_for_harness(
        flat_tpl,
        harness=HarnessId.OPENCODE,
        templates=_SimpleFlatTemplateAdapter(),
    )
    assert b"Run flat-skill on opencode" in flat_rendered.artifacts[0].content

    # Empty rendered body and CRLF text artifact rejected.
    empty_tpl = SkillTemplate(
        frontmatter=SkillFrontmatterSpec(
            name=RawSpecSkillName("empty-body"),
            description="Renders blank.",
        ),
        body=TemplateRoleBody(
            kind="template", template="{{blank}}", template_vars=pmap_from({"blank": "   "})
        ),
    )
    with pytest.raises(DomainError) as blank_err:
        _ = emit_skill_for_harness(empty_tpl, harness=HarnessId.AGENT_SKILLS)
    assert blank_err.value.reason_code is ReasonCode.TEMPLATE_RENDER_ERROR

    with pytest.raises(DomainError) as crlf_err:
        _ = make_skill_text_artifact(
            rel_path="skills/x/SKILL.md",
            text="a\r\nb\n",
            target=HarnessId.AGENT_SKILLS,
            skill_name="x",
        )
    assert crlf_err.value.exit_code is ExitCode.VALIDATION

    # APFS/NFC collision between Codex sidecar and manual agents/openai.yaml resource.
    colliding_codex = SkillTemplate(
        frontmatter=SkillFrontmatterSpec(
            name=RawSpecSkillName("collide-sidecar"),
            description="Collides with openai sidecar.",
        ),
        body=MarkdownRoleBody(kind="markdown", markdown="# Body"),
        sidecar=OpenAiSkillSidecar(policy=OpenAiSkillPolicy(allow_implicit_invocation=True)),
        resources=(
            SkillResourceFile(
                rel_path=RawSafeRelPath("agents/OPENAI.YAML"),
                category="asset",
                content="policy: {}\n",
            ),
        ),
    )
    with pytest.raises(DomainError) as col_err:
        _ = emit_skill_for_harness(colliding_codex, harness=HarnessId.CODEX)
    assert col_err.value.reason_code is ReasonCode.PATH_COLLISION


# ---------------------------------------------------------------------------
# 2. On-disk validate_skill_dir tests (real repo smoke + adversarial cases)
# ---------------------------------------------------------------------------


def test_validate_real_artagon_agent_skill_directory() -> None:
    assert REAL_SKILL_DIR.is_dir()
    for profile in (
        SkillComplianceProfile.SPEC,
        SkillComplianceProfile.PORTABLE,
        SkillComplianceProfile.UPLOAD,
        SkillComplianceProfile.ARTAGON,
    ):
        report = validate_skill_dir(REAL_SKILL_DIR, profile=profile)
        assert report.ok, f"Unexpected errors for {profile}: {report.diagnostics}"
        assert report.skill_name == "artagon-agent-skill"
        assert report.metrics.file_count >= 10
        assert report.metrics.desc_chars > 0


def test_validate_skill_dir_edge_cases_and_profiles(tmp_path: Path) -> None:
    # Clean directory passes portable & artagon.
    good_dir = tmp_path / "good-skill"
    _write_clean_skill_dir(good_dir)
    report = validate_skill_dir(good_dir, profile=SkillComplianceProfile.ARTAGON)
    assert report.ok
    assert report.warning_count == 0

    # Lowercase skill.md emits WARNING on InMemoryFilesystemFake (case-sensitive).
    fake_fs = InMemoryFilesystemFake()
    lower_root = Path("/virtual/lower-skill")
    fake_fs.add_file(
        lower_root,
        "skill.md",
        b"---\nname: lower-skill\ndescription: Valid lowercase skill.\n---\n\n# Body\n",
    )
    lower_report = validate_skill_dir(
        lower_root, profile=SkillComplianceProfile.PORTABLE, fs=fake_fs
    )
    assert lower_report.ok
    assert lower_report.has_code("skill_md_lowercase")

    # Missing SKILL.md -> ERROR.
    empty_dir = tmp_path / "empty-skill"
    empty_dir.mkdir()
    missing_report = validate_skill_dir(empty_dir, profile=SkillComplianceProfile.PORTABLE)
    assert not missing_report.ok
    assert missing_report.has_code("skill_md_missing")

    # Broken link, nested SKILL.md, nested skill.md, and Glassworm hidden Unicode.
    broken_dir = tmp_path / "broken-skill"
    _write_clean_skill_dir(broken_dir, name="broken-skill")
    (broken_dir / "SKILL.md").write_text(
        "---\n"
        "name: broken-skill\n"
        "description: Contains broken link and \u202e hidden bidi.\n"
        "---\n\n"
        "See [missing](references/does-not-exist.md) and [guide](references/guide.md).\n",
        encoding="utf-8",
    )
    (broken_dir / "references" / "guide.md").write_text(
        "Deep [leaf](leaf.md) ref.\n", encoding="utf-8"
    )
    (broken_dir / "references" / "leaf.md").write_text("# Leaf\n", encoding="utf-8")
    (broken_dir / "sub").mkdir()
    (broken_dir / "sub" / "SKILL.md").write_text("# nested\n", encoding="utf-8")
    (broken_dir / "sub2").mkdir()
    (broken_dir / "sub2" / "skill.md").write_text("# nested lower\n", encoding="utf-8")
    upload_rep = validate_skill_dir(broken_dir, profile=SkillComplianceProfile.UPLOAD)
    assert not upload_rep.ok
    assert upload_rep.has_code("link_missing")
    assert upload_rep.has_code("hidden_unicode_critical")
    assert upload_rep.has_code("reference_depth_exceeded")
    assert upload_rep.has_code("nested_skill_md")
    nested_diags = [d for d in upload_rep.diagnostics if d.code == "nested_skill_md"]
    assert all(d.severity is DiagnosticSeverity.ERROR for d in nested_diags)

    # NFKC dir-name parity (NFD dir matches NFC name under SPEC profile) vs mismatch.
    nfc_name = unicodedata.normalize("NFC", "caf\u00e9-skill")
    nfd_dir = tmp_path / unicodedata.normalize("NFD", "caf\u00e9-skill")
    _write_clean_skill_dir(nfd_dir, name=nfc_name)
    spec_rep = validate_skill_dir(nfd_dir, profile=SkillComplianceProfile.SPEC)
    assert spec_rep.ok
    port_rep = validate_skill_dir(nfd_dir, profile=SkillComplianceProfile.PORTABLE)
    assert not port_rep.ok
    assert port_rep.has_code("name_invalid_portable")

    mismatch_dir = tmp_path / "wrong-dir-name"
    _write_clean_skill_dir(mismatch_dir, name="other-name")
    mismatch_rep = validate_skill_dir(mismatch_dir, profile=SkillComplianceProfile.SPEC)
    assert not mismatch_rep.ok
    assert mismatch_rep.has_code("name_dir_mismatch")

    # Malformed frontmatter / UTF-8 / YAML / non-mapping.
    for case_name, content, expected_code in (
        ("bad-utf8", b"\xff\xfeinvalid", "skill_md_invalid_utf8"),
        ("no-fm", b"# Just markdown\n", "frontmatter_invalid"),
        ("bad-yaml", b"---\nname: [unclosed\n---\n\n# Body\n", "frontmatter_yaml_invalid"),
        ("list-fm", b"---\n- not\n- a-map\n---\n\n# Body\n", "frontmatter_not_mapping"),
    ):
        case_root = Path(f"/virtual/{case_name}")
        fake_fs.add_file(case_root, "SKILL.md", content)
        rep = validate_skill_dir(case_root, profile=SkillComplianceProfile.PORTABLE, fs=fake_fs)
        assert not rep.ok
        assert rep.has_code(expected_code)


def test_validate_skill_dir_rejects_symlinks_hardlinks_and_fifos(tmp_path: Path) -> None:
    # Nested symlink inside real POSIX directory rejected via DirFdFilesystemAdapter.
    sym_dir = tmp_path / "sym-skill"
    _write_clean_skill_dir(sym_dir)
    outside = tmp_path / "outside.txt"
    outside.write_text("secret\n", encoding="utf-8")
    (sym_dir / "references" / "leak.md").symlink_to(outside)
    with pytest.raises(DomainError) as sym_err:
        _ = validate_skill_dir(sym_dir)
    assert sym_err.value.exit_code is ExitCode.PATH_SAFETY
    assert sym_err.value.reason_code is ReasonCode.SYMLINK_REJECTED

    # Hardlink on SKILL.md rejected via DirFdFilesystemAdapter.
    hl_dir = tmp_path / "hardlink-skill"
    hl_dir.mkdir()
    src_file = tmp_path / "shared-skill.md"
    src_file.write_text("---\nname: hardlink-skill\ndescription: x\n---\n\n# B\n", encoding="utf-8")
    os.link(src_file, hl_dir / "SKILL.md")
    with pytest.raises(DomainError) as hl_err:
        _ = validate_skill_dir(hl_dir)
    assert hl_err.value.exit_code is ExitCode.PATH_SAFETY
    assert hl_err.value.reason_code is ReasonCode.HARDLINK_REJECTED

    # FIFO on SKILL.md rejected via real POSIX mkfifo AND InMemoryFilesystemFake.
    fifo_dir = tmp_path / "fifo-skill"
    fifo_dir.mkdir()
    os.mkfifo(fifo_dir / "SKILL.md")
    with pytest.raises(DomainError) as fifo_err:
        _ = validate_skill_dir(fifo_dir)
    assert fifo_err.value.exit_code is ExitCode.PATH_SAFETY
    assert fifo_err.value.reason_code is ReasonCode.SPECIAL_FILE_REJECTED

    fake_fs = InMemoryFilesystemFake()
    vroot = Path("/virtual/fifo")
    fake_fs.add_fifo(vroot, "SKILL.md")
    root_handle = fake_fs.open_root(vroot, writable=False)
    try:
        with pytest.raises(DomainError) as fake_fifo_err:
            _ = validate_skill_root(root_handle, dir_name="fifo", fs=fake_fs)
        assert fake_fifo_err.value.reason_code is ReasonCode.SPECIAL_FILE_REJECTED
    finally:
        fake_fs.close_root(root_handle)


# ---------------------------------------------------------------------------
# 3. Adversarial archive security tests (.zip and .tar.gz)
# ---------------------------------------------------------------------------


def _make_raw_zip(members: list[tuple[zipfile.ZipInfo, bytes]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for zinfo, payload in members:
            if zinfo.compress_type == zipfile.ZIP_STORED:
                zinfo.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(zinfo, payload)
    return buf.getvalue()


def _make_raw_targz(
    members: list[tuple[tarfile.TarInfo, bytes | None]],
    *,
    fmt: int = tarfile.PAX_FORMAT,
) -> bytes:
    buf = io.BytesIO()
    with (
        gzip.GzipFile(filename="", mode="wb", fileobj=buf, mtime=0) as gz,
        tarfile.open(fileobj=gz, mode="w", format=fmt) as tf,
    ):
        for info, payload in members:
            if payload is None:
                tf.addfile(info)
            else:
                info.size = len(payload)
                tf.addfile(info, io.BytesIO(payload))
    return buf.getvalue()


def test_archive_pack_determinism_and_roundtrip(tmp_path: Path) -> None:
    skill_dir = tmp_path / "demo-skill"
    _write_clean_skill_dir(skill_dir)
    # Inject CRLF into a text file to verify LF normalization on pack.
    (skill_dir / "references" / "crlf.md").write_bytes(b"line1\r\nline2\r\n")

    for fmt in ("zip", "tar.gz"):
        pack1 = pack_skill_dir(skill_dir, archive_format=fmt, prefix="demo-skill")
        pack2 = pack_skill_dir(skill_dir, archive_format=fmt, prefix="demo-skill")
        assert pack1.archive_bytes == pack2.archive_bytes
        assert pack1.sha256 == pack2.sha256
        assert pack1.entries == tuple(sorted(pack1.entries, key=str))
        assert pack1.to_summary_dict()["archive_format"] == fmt

        dest_dir = tmp_path / f"unpacked-{fmt.replace('.', '_')}"
        dest_dir.mkdir()
        adapter = DirFdFilesystemAdapter()
        root = adapter.open_root(dest_dir, writable=True)
        try:
            unpacked = unpack_skill_archive(
                pack1.archive_bytes,
                root,
                archive_format=fmt,
                fs=adapter,
            )
            assert unpacked.written == pack1.entries
            assert unpacked.to_summary_dict()["entry_count"] == len(pack1.entries)
        finally:
            adapter.close_root(root)
        assert (
            dest_dir / "demo-skill" / "references" / "crlf.md"
        ).read_bytes() == b"line1\nline2\n"
        assert (
            dest_dir / "demo-skill" / "assets" / "logo.png"
        ).read_bytes() == b"\x89PNG\r\n\x1a\n\x00\x01\xff"
        script_mode = stat.S_IMODE((dest_dir / "demo-skill" / "scripts" / "run.sh").stat().st_mode)
        assert script_mode == 0o755
        md_mode = stat.S_IMODE((dest_dir / "demo-skill" / "SKILL.md").stat().st_mode)
        assert md_mode == 0o644

    # Direct pack_skill_archive over ConfinedRoot also works.
    fake_fs = InMemoryFilesystemFake()
    sroot = Path("/virtual/src")
    fake_fs.add_file(sroot, "SKILL.md", b"# hi\n")
    h = fake_fs.open_root(sroot, writable=False)
    try:
        res = pack_skill_archive(h, fs=fake_fs, archive_format="zip")
        assert res.entries == (RawSafeRelPath("SKILL.md"),)
    finally:
        fake_fs.close_root(h)


@pytest.mark.parametrize(
    "bad_name",
    [
        "../escape.txt",
        "sub/../../escape.txt",
        "/etc/passwd",
        "\\windows\\system.ini",
        "C:evil.txt",
        "./SKILL.md",
        "a/./b.md",
        "bad\x00name.txt",
        "ctrl\x07name.txt",
        "cr\rname.txt",
    ],
)
def test_archive_rejects_zip_slip_and_tar_slip(bad_name: str) -> None:
    fake_fs = InMemoryFilesystemFake()
    dest = fake_fs.open_root(Path("/virtual/dest"), writable=True)
    try:
        if "\x00" in bad_name:
            # Inject raw NUL byte into wire ZIP headers (bypassing ZipInfo.__init__ truncation).
            placeholder = bad_name.replace("\x00", "X")
            raw_zip = _make_raw_zip([(zipfile.ZipInfo(placeholder), b"pwn")])
            z_bytes = raw_zip.replace(placeholder.encode("utf-8"), bad_name.encode("utf-8"))
        else:
            z_bytes = _make_raw_zip([(zipfile.ZipInfo(bad_name), b"pwn")])
        with pytest.raises(DomainError) as z_err:
            _ = unpack_skill_archive(z_bytes, dest, archive_format="zip", fs=fake_fs)
        assert z_err.value.exit_code is ExitCode.PATH_SAFETY

        t_info = tarfile.TarInfo("placeholder.txt" if "\x00" in bad_name else bad_name)
        if "\x00" in bad_name:
            t_info.pax_headers = {"path": bad_name}
        t_bytes = _make_raw_targz([(t_info, b"pwn")], fmt=tarfile.PAX_FORMAT)
        with pytest.raises(DomainError) as t_err:
            _ = unpack_skill_archive(t_bytes, dest, archive_format="tar.gz", fs=fake_fs)
        assert t_err.value.exit_code is ExitCode.PATH_SAFETY
        assert fake_fs.list_regular_files(dest) == ()
    finally:
        fake_fs.close_root(dest)


def test_archive_rejects_symlinks_hardlinks_and_special_files() -> None:
    fake_fs = InMemoryFilesystemFake()
    dest = fake_fs.open_root(Path("/virtual/dest"), writable=True)
    try:
        # ZIP symlink (0o120777 << 16).
        z_sym = zipfile.ZipInfo("references/link.md")
        z_sym.external_attr = (stat.S_IFLNK | 0o777) << 16
        with pytest.raises(DomainError) as z_sym_err:
            _ = unpack_skill_archive(
                _make_raw_zip([(z_sym, b"/etc/passwd")]), dest, archive_format="zip", fs=fake_fs
            )
        assert z_sym_err.value.reason_code is ReasonCode.SYMLINK_REJECTED

        # ZIP FIFO special file.
        z_fifo = zipfile.ZipInfo("references/pipe")
        z_fifo.external_attr = (stat.S_IFIFO | 0o644) << 16
        with pytest.raises(DomainError) as z_fifo_err:
            _ = unpack_skill_archive(
                _make_raw_zip([(z_fifo, b"")]), dest, archive_format="zip", fs=fake_fs
            )
        assert z_fifo_err.value.reason_code is ReasonCode.SPECIAL_FILE_REJECTED

        # TAR symlink, hardlink, and FIFO.
        t_sym = tarfile.TarInfo("references/link.md")
        t_sym.type = tarfile.SYMTYPE
        t_sym.linkname = "/etc/passwd"
        with pytest.raises(DomainError) as t_sym_err:
            _ = unpack_skill_archive(
                _make_raw_targz([(t_sym, None)]), dest, archive_format="tar.gz", fs=fake_fs
            )
        assert t_sym_err.value.reason_code is ReasonCode.SYMLINK_REJECTED

        t_lnk = tarfile.TarInfo("references/hard.md")
        t_lnk.type = tarfile.LNKTYPE
        t_lnk.linkname = "SKILL.md"
        with pytest.raises(DomainError) as t_lnk_err:
            _ = unpack_skill_archive(
                _make_raw_targz([(t_lnk, None)]), dest, archive_format="tar.gz", fs=fake_fs
            )
        assert t_lnk_err.value.reason_code is ReasonCode.HARDLINK_REJECTED

        t_fifo = tarfile.TarInfo("references/pipe")
        t_fifo.type = tarfile.FIFOTYPE
        with pytest.raises(DomainError) as t_fifo_err:
            _ = unpack_skill_archive(
                _make_raw_targz([(t_fifo, None)]), dest, archive_format="tar.gz", fs=fake_fs
            )
        assert t_fifo_err.value.reason_code is ReasonCode.SPECIAL_FILE_REJECTED
    finally:
        fake_fs.close_root(dest)


def test_archive_rejects_decompression_bombs_entry_caps_encryption_and_header_mismatch() -> None:
    fake_fs = InMemoryFilesystemFake()
    dest = fake_fs.open_root(Path("/virtual/dest"), writable=True)
    try:
        # 2 MiB zero bomb compresses tiny, rejected against 64 KiB cap!
        bomb_payload = b"\x00" * (2 * 1024 * 1024)
        zip_bomb = _make_raw_zip([(zipfile.ZipInfo("assets/bomb.bin"), bomb_payload)])
        assert len(zip_bomb) < 10_000
        with pytest.raises(DomainError) as zb_err:
            _ = unpack_skill_archive(
                zip_bomb, dest, archive_format="zip", fs=fake_fs, max_uncompressed_bytes=64_000
            )
        assert zb_err.value.exit_code is ExitCode.POLICY

        tar_bomb = _make_raw_targz([(tarfile.TarInfo("assets/bomb.bin"), bomb_payload)])
        assert len(tar_bomb) < 10_000
        with pytest.raises(DomainError) as tb_err:
            _ = unpack_skill_archive(
                tar_bomb, dest, archive_format="tar.gz", fs=fake_fs, max_uncompressed_bytes=64_000
            )
        assert tb_err.value.exit_code is ExitCode.POLICY

        # BoundedGzipReader directly enforces raw stream cap.
        reader = BoundedGzipReader(io.BytesIO(b"A" * 100), max_bytes=32)
        assert reader.readable()
        with pytest.raises(DomainError) as br_err:
            _ = reader.read(64)
        assert br_err.value.exit_code is ExitCode.POLICY

        # Entry count cap for both zip and tar.gz.
        many_zip = _make_raw_zip([(zipfile.ZipInfo(f"references/f{i}.md"), b"x") for i in range(6)])
        with pytest.raises(DomainError) as ze_err:
            _ = unpack_skill_archive(
                many_zip, dest, archive_format="zip", fs=fake_fs, max_entries=5
            )
        assert ze_err.value.exit_code is ExitCode.POLICY

        many_tar = _make_raw_targz(
            [(tarfile.TarInfo(f"references/f{i}.md"), b"x") for i in range(6)]
        )
        with pytest.raises(DomainError) as te_err:
            _ = unpack_skill_archive(
                many_tar, dest, archive_format="tar.gz", fs=fake_fs, max_entries=5
            )
        assert te_err.value.exit_code is ExitCode.POLICY

        # Encrypted ZIP entry (set general-purpose bit 0 in local header + central dir).
        valid_zip = bytearray(_make_raw_zip([(zipfile.ZipInfo("SKILL.md"), b"hello")]))
        # Local file header flags at offset 6..8, central directory header signature PK\x01\x02 flags at +8..+10.
        valid_zip[6] |= 0x01
        cd_pos = valid_zip.index(b"PK\x01\x02")
        valid_zip[cd_pos + 8] |= 0x01
        with pytest.raises(DomainError) as enc_err:
            _ = unpack_skill_archive(bytes(valid_zip), dest, archive_format="zip", fs=fake_fs)
        assert enc_err.value.exit_code is ExitCode.POLICY

        # ZIP local-vs-central header mismatch (tamper uncompressed size in local header at offset 22..26).
        tampered = bytearray(_make_raw_zip([(zipfile.ZipInfo("SKILL.md"), b"hello")]))
        struct.pack_into("<I", tampered, 22, 9999)
        with pytest.raises(DomainError) as hdr_err:
            _ = unpack_skill_archive(bytes(tampered), dest, archive_format="zip", fs=fake_fs)
        assert hdr_err.value.exit_code is ExitCode.VALIDATION

        # Corrupted archive bytes rejected cleanly.
        with pytest.raises(DomainError) as bad_z:
            _ = unpack_skill_archive(b"not-a-zip", dest, archive_format="zip", fs=fake_fs)
        assert bad_z.value.exit_code is ExitCode.VALIDATION
        with pytest.raises(DomainError) as bad_t:
            _ = unpack_skill_archive(b"not-a-tgz", dest, archive_format="tar.gz", fs=fake_fs)
        assert bad_t.value.exit_code is ExitCode.VALIDATION

        # APFS case-colliding entries inside archive rejected.
        col_zip = _make_raw_zip(
            [(zipfile.ZipInfo("SKILL.md"), b"a"), (zipfile.ZipInfo("skill.md"), b"b")]
        )
        with pytest.raises(DomainError) as col_err:
            _ = unpack_skill_archive(col_zip, dest, archive_format="zip", fs=fake_fs)
        assert col_err.value.reason_code is ReasonCode.PATH_COLLISION

        # Empty path rejected.
        with pytest.raises(DomainError) as empty_path_err:
            _ = validate_archive_member_path("", is_dir=False)
        assert empty_path_err.value.exit_code is ExitCode.PATH_SAFETY
    finally:
        fake_fs.close_root(dest)


@pytest.mark.parametrize(
    "forbidden_path",
    [
        "hooks.json",
        "nested/hooks.json",
        "settings.json",
        "settings.local.json",
        "config.toml",
        ".mcp.json",
        "mcp.json",
        "mcp_config.json",
        "hooks/pre-tool.sh",
        "skill/bin/tool",
        ".env",
        "credentials.json",
    ],
)
def test_archive_refuses_executable_config_hook_and_bin_payloads(forbidden_path: str) -> None:
    fake_fs = InMemoryFilesystemFake()
    dest = fake_fs.open_root(Path("/virtual/dest"), writable=True)
    try:
        # Include a benign SKILL.md BEFORE the forbidden payload to verify zero partial writes!
        z_bytes = _make_raw_zip(
            [(zipfile.ZipInfo("SKILL.md"), b"# ok\n"), (zipfile.ZipInfo(forbidden_path), b"{}\n")]
        )
        with pytest.raises(DomainError) as z_err:
            _ = unpack_skill_archive(z_bytes, dest, archive_format="zip", fs=fake_fs)
        assert z_err.value.exit_code is ExitCode.POLICY
        assert fake_fs.list_regular_files(dest) == ()

        t_bytes = _make_raw_targz(
            [(tarfile.TarInfo("SKILL.md"), b"# ok\n"), (tarfile.TarInfo(forbidden_path), b"{}\n")]
        )
        with pytest.raises(DomainError) as t_err:
            _ = unpack_skill_archive(t_bytes, dest, archive_format="tar.gz", fs=fake_fs)
        assert t_err.value.exit_code is ExitCode.POLICY
        assert fake_fs.list_regular_files(dest) == ()
    finally:
        fake_fs.close_root(dest)


def test_archive_unpack_handles_valid_dirs_and_clamps_setuid_modes() -> None:
    fake_fs = InMemoryFilesystemFake()
    dest = fake_fs.open_root(Path("/virtual/dest"), writable=True)
    try:
        dir_info = zipfile.ZipInfo("scripts/")
        dir_info.external_attr = (stat.S_IFDIR | 0o755) << 16
        script_info = zipfile.ZipInfo("scripts/run.sh")
        script_info.external_attr = (stat.S_IFREG | 0o4777) << 16
        doc_info = zipfile.ZipInfo("SKILL.md")
        doc_info.external_attr = (stat.S_IFREG | 0o4777) << 16
        z_bytes = _make_raw_zip(
            [(dir_info, b""), (script_info, b"#!/bin/sh\n"), (doc_info, b"# s\n")]
        )
        res = unpack_skill_archive(z_bytes, dest, archive_format="zip", fs=fake_fs)
        assert len(res.written) == 2
        assert fake_fs.read_regular_snapshot(dest, RawSafeRelPath("scripts/run.sh")).mode == 0o755
        assert fake_fs.read_regular_snapshot(dest, RawSafeRelPath("SKILL.md")).mode == 0o644

        # Forbidden directory entry alone (hooks/) is rejected even with zero files inside.
        bad_dir = zipfile.ZipInfo("hooks/")
        bad_dir.external_attr = (stat.S_IFDIR | 0o755) << 16
        with pytest.raises(DomainError) as bad_dir_err:
            _ = unpack_skill_archive(
                _make_raw_zip([(bad_dir, b"")]), dest, archive_format="zip", fs=fake_fs
            )
        assert bad_dir_err.value.exit_code is ExitCode.POLICY
    finally:
        fake_fs.close_root(dest)


# ---------------------------------------------------------------------------
# 4. APM emitter determinism, framed tree SHA-256, and confined loaders
# ---------------------------------------------------------------------------


def test_apm_emitter_framed_sha256_determinism_and_roundtrip_loaders(tmp_path: Path) -> None:
    entries_a = [
        (RawSafeRelPath("skills/demo/SKILL.md"), b"hello\n"),
        (RawSafeRelPath("skills/demo/scripts/run.sh"), b"#!/bin/sh\n"),
    ]
    # Order-independent framed tree SHA-256, sensitive to path/content boundary framing!
    hash_1 = compute_framed_tree_sha256(entries_a)
    hash_2 = compute_framed_tree_sha256(list(reversed(entries_a)))
    assert hash_1 == hash_2
    assert hash_1.startswith("sha256:")
    assert len(hash_1) == 71

    boundary_a = compute_framed_tree_sha256(
        [(RawSafeRelPath("a"), b"bc"), (RawSafeRelPath("d"), b"e")]
    )
    boundary_b = compute_framed_tree_sha256(
        [(RawSafeRelPath("ab"), b"c"), (RawSafeRelPath("d"), b"e")]
    )
    assert boundary_a != boundary_b

    with pytest.raises(DomainError) as col_err:
        _ = compute_framed_tree_sha256(
            [(RawSafeRelPath("skills/A.md"), b"1"), (RawSafeRelPath("skills/a.md"), b"2")]
        )
    assert col_err.value.reason_code is ReasonCode.PATH_COLLISION

    # Export record computes raw vs LF-normalized SHA-256 cleanly and rejects bad modes.
    crlf_rec = compute_export_record(
        RawSafeRelPath("skills/demo/SKILL.md"), "skill", b"a\r\nb\r\n", mode=0o644
    )
    assert crlf_rec.sha256 != crlf_rec.normalized_sha256
    assert crlf_rec.mode == "0644"
    bin_rec = compute_export_record(
        RawSafeRelPath("skills/demo/assets/x.bin"), "skill", b"\xff\xfe\r\n", mode=0o644
    )
    assert bin_rec.sha256 == bin_rec.normalized_sha256
    with pytest.raises(DomainError) as bad_mode_err:
        _ = compute_export_record(RawSafeRelPath("skills/demo/x"), "skill", b"x", mode=0o777)
    assert bad_mode_err.value.exit_code is ExitCode.VALIDATION

    # Emit apm.yml, apm.lock.yaml (v4), and apm.exports.json (v1), then round-trip through loaders!
    manifest = ApmManifest(
        schema_url="https://apm.example.test/schema.json",
        name=RawPortableSkillName("demo-pkg"),
        version="1.2.3",
        description="Portable skill bundle.",
        author="Artagon",
        license="MIT",
        targets=("agent-skills",),
        type="skill",
        includes=("skills",),
        dependencies=ApmDependencies(apm=(), mcp=(), lsp=()),
        dev_dependencies=ApmDependencies(apm=("dev/helper",)),
        scripts=pmap_from({"lint": "python3 scripts/lint.py"}),
    )
    m_art = emit_apm_manifest(manifest)
    (tmp_path / "apm.yml").write_bytes(m_art.content)
    loaded_manifest = load_apm_manifest(tmp_path / "apm.yml")
    assert loaded_manifest == manifest

    extra_dep = ApmLockDependency(
        name="upstream-dep",
        source="git",
        repo_url="https://github.com/example/upstream",
        requested_ref="v1.0.0",
        resolved_ref="v1.0.0",
        resolved_commit="0123456789abcdef0123456789abcdef01234567",
        content_hash=compute_framed_file_sha256(b"upstream"),
        deployed_files=(RawSafeRelPath("skills/up/SKILL.md"),),
    )
    lock_v4 = build_apm_lockfile_v4(
        package_name="demo-pkg",
        apm_version="0.29.0",
        tree_entries=entries_a,
        generated_at="2026-11-29T00:00:00Z",
        extra_dependencies=(extra_dep,),
    )
    l_art = emit_apm_lockfile(lock_v4, package_name="demo-pkg")
    (tmp_path / "apm.lock.yaml").write_bytes(l_art.content)
    loaded_lock = load_apm_lockfile(tmp_path / "apm.lock.yaml")
    assert loaded_lock.lockfile_version == "4"
    assert loaded_lock == lock_v4

    pkg_records = (
        compute_export_record(RawSafeRelPath("skills/demo/SKILL.md"), "skill", b"hello\n"),
        compute_export_record(
            RawSafeRelPath("skills/demo/scripts/run.sh"), "skill", b"#!/bin/sh\n", mode=0o755
        ),
    )
    prov_records = (
        compute_export_record(RawSafeRelPath("apm.yml"), "manifest", m_art.content),
        compute_export_record(RawSafeRelPath("apm.lock.yaml"), "lock", l_art.content),
    )
    native_records = (
        compute_export_record(
            RawSafeRelPath(".claude-plugin/plugin.json"),
            "native-manifest",
            b'{"name":"demo-pkg"}\n',
        ),
    )
    exports = build_apm_exports_manifest(
        package_name=RawPortableSkillName("demo-pkg"),
        package_version="1.2.3",
        apm_version="0.29.0",
        targets=("agent-skills",),
        includes=("skills",),
        skills=(RawPortableSkillName("demo"),),
        package_files=pkg_records,
        provenance_files=prov_records,
        native_references=native_records,
    )
    e_art = emit_apm_exports(exports)
    (tmp_path / "apm.exports.json").write_bytes(e_art.content)
    loaded_exports = load_apm_exports(tmp_path / "apm.exports.json")
    assert loaded_exports.format_version == 1
    assert loaded_exports == exports
    assert all(rec.role == "skill" for rec in loaded_exports.package_files)
    assert all(rec.role == "native-manifest" for rec in loaded_exports.native_references)

    # Real repo APM fixtures load cleanly through our confined loaders!
    real_m = load_apm_manifest(REAL_PLUGIN_DIR / "apm.yml")
    assert str(real_m.name) == "artagon-agent-skill"
    real_l = load_apm_lockfile(REAL_PLUGIN_DIR / "apm.lock.yaml")
    assert real_l.lockfile_version == "1"
    real_e = load_apm_exports(REAL_PLUGIN_DIR / "apm.exports.json")
    assert real_e.format_version == 1


def test_skill_loaders_roundtrip_and_zero_leak_validation_errors(tmp_path: Path) -> None:
    tpl = _rich_skill_template()
    bundle = SkillBundle(name=RawKebabSlug("my-skills"), skills=(tpl,))
    bundle_json = tmp_path / "skills.json"
    bundle_json.write_text(
        json.dumps(bundle.model_dump(mode="json", by_alias=True)), encoding="utf-8"
    )
    loaded_bundle = load_skill_bundle(bundle_json)
    assert loaded_bundle.name == bundle.name

    # Single SkillTemplate wrapped automatically into a 1-skill SkillBundle.
    tpl_yaml = tmp_path / "single.yaml"
    tpl_yaml.write_text(
        yaml.safe_dump(tpl.model_dump(mode="json", by_alias=True), sort_keys=False),
        encoding="utf-8",
    )
    loaded_single = load_skill_template(tpl_yaml)
    assert loaded_single.frontmatter.name == tpl.frontmatter.name
    wrapped = load_skill_bundle(tpl_yaml)
    assert str(wrapped.name) == "code-review-helper"

    # load_skill_bundle_from_root returns bundle + SHA-256.
    adapter = DirFdFilesystemAdapter()
    root = adapter.open_root(tmp_path, writable=False)
    try:
        from_root, digest = load_skill_bundle_from_root(
            root, RawSafeRelPath("skills.json"), adapter
        )
        assert from_root.name == bundle.name
        assert len(str(digest)) == 64
    finally:
        adapter.close_root(root)

    # Zero-leak validation_error_details: canary secret in unknown field / bad value must NOT leak!
    canary = "CANARY_SUPER_SECRET_9999"
    bad_spec = tmp_path / "bad.json"
    bad_spec.write_text(
        json.dumps(
            {"schema_version": "skill-gen/v1", "name": canary, "skills": [], canary: canary}
        ),
        encoding="utf-8",
    )
    with pytest.raises(DomainError) as err_info:
        _ = load_skill_bundle(bad_spec)
    assert err_info.value.exit_code is ExitCode.VALIDATION
    serialized_err = json.dumps(err_info.value.to_dict())
    assert canary not in serialized_err

    # Unsupported extension, missing file, non-UTF-8, non-mapping root.
    txt_file = tmp_path / "spec.txt"
    txt_file.write_text("hi\n", encoding="utf-8")
    with pytest.raises(DomainError) as ext_err:
        _ = load_skill_bundle(txt_file)
    assert ext_err.value.reason_code is ReasonCode.SCHEMA_PARSE_ERROR

    with pytest.raises(DomainError) as miss_err:
        _ = load_skill_bundle(tmp_path / "missing.yaml")
    assert miss_err.value.exit_code is ExitCode.IO_CONFIG

    list_json = tmp_path / "list.json"
    list_json.write_text("[1, 2, 3]\n", encoding="utf-8")
    with pytest.raises(DomainError) as list_err:
        _ = load_skill_bundle(list_json)
    assert list_err.value.exit_code is ExitCode.VALIDATION


# ---------------------------------------------------------------------------
# 5. Compiler write/drift (ExitCode.DRIFT = 10) and Draft 2020-12 schemas
# ---------------------------------------------------------------------------


def test_compiler_write_drift_and_all_five_json_schemas() -> None:
    tpl = _rich_skill_template(
        targets=(HarnessId.AGENT_SKILLS, HarnessId.CODEX, HarnessId.COPILOT, HarnessId.KIMI)
    )
    bundle = SkillBundle(name=RawKebabSlug("multi"), skills=(tpl,))
    result = compile_skill_bundle(bundle)
    assert len(result.artifacts) > 8

    fake_fs = InMemoryFilesystemFake()
    out_path = Path("/virtual/out")
    root = fake_fs.open_root(out_path, writable=True)
    try:
        # Initial drift reports all MISSING.
        initial_drift = check_skill_bundle(result, root, fake_fs)
        assert initial_drift.has_drift
        assert all(entry.kind is DriftKind.MISSING for entry in initial_drift.entries)

        # Write atomically then verify idempotency & zero drift.
        w1 = write_skill_bundle(result, root, fake_fs)
        assert w1.error is None
        assert len(w1.written) == len(result.artifacts)
        assert w1.unchanged == ()

        w2 = write_skill_bundle(result, root, fake_fs)
        assert w2.error is None
        assert w2.written == ()
        assert len(w2.unchanged) == len(result.artifacts)

        clean_drift = check_skill_bundle(result, root, fake_fs)
        assert not clean_drift.has_drift

        # Mutate text file, binary file, mode, and symlink -> classify every DriftKind!
        md_path = RawSafeRelPath("skills/code-review-helper/SKILL.md")
        bin_path = RawSafeRelPath("skills/code-review-helper/assets/icon.png")
        script_path = RawSafeRelPath("skills/code-review-helper/scripts/check.sh")
        ref_path = RawSafeRelPath("skills/code-review-helper/references/checklist.md")
        fake_fs.add_file(out_path, str(md_path), b"drifted text\n", mode=0o644)
        fake_fs.add_file(out_path, str(bin_path), b"\x89PNG\x00changed", mode=0o644)
        fake_fs.add_file(
            out_path,
            str(script_path),
            next(a.content for a in result.artifacts if a.rel_path == script_path),
            mode=0o644,
        )
        fake_fs.add_symlink(out_path, str(ref_path), "/etc/passwd")
        mutated_drift = check_skill_bundle(result, root, fake_fs)
        by_path = {entry.rel_path: entry for entry in mutated_drift.entries}
        assert by_path[md_path].kind is DriftKind.MODIFIED
        assert by_path[md_path].diff is None
        assert by_path[md_path].actual_sha256 != by_path[md_path].expected_sha256
        assert by_path[bin_path].kind is DriftKind.MODIFIED
        assert by_path[bin_path].diff is None
        assert by_path[script_path].kind is DriftKind.MODE_CHANGED
        assert by_path[ref_path].kind is DriftKind.SYMLINK_REJECTED

        # Non-UTF-8 bytes in a UTF-8 artifact -> MALFORMED_EXISTING.
        fake_fs.add_file(out_path, str(md_path), b"\xff\xfe\xfd", mode=0o644)
        malformed_drift = check_skill_bundle(result, root, fake_fs)
        assert any(
            e.rel_path == md_path and e.kind is DriftKind.MALFORMED_EXISTING
            for e in malformed_drift.entries
        )

        # Partial write failure captured in WriteReport.
        fail_fs = InMemoryFilesystemFake()
        fail_fs.inject_fail_on_write_index(2)
        fail_root = fail_fs.open_root(Path("/virtual/fail"), writable=True)
        try:
            fail_report = write_skill_bundle(result, fail_root, fail_fs)
            assert fail_report.error is not None
            assert len(fail_report.written) == 1
            assert fail_report.failed_at is not None
        finally:
            fail_fs.close_root(fail_root)
    finally:
        fake_fs.close_root(root)

    # All 5 Draft 2020-12 schema scopes are valid schemas and deterministic.
    for scope in SkillSchemaScope:
        schema_dict = export_skill_schema(scope)
        assert schema_dict["$schema"] == "https://json-schema.org/draft/2020-12/schema"
        jsonschema.Draft202012Validator.check_schema(schema_dict)
        rendered_1 = render_skill_schema(scope)
        rendered_2 = render_skill_schema(scope)
        assert rendered_1 == rendered_2
        assert rendered_1.endswith("\n")


# ---------------------------------------------------------------------------
# 6. CLI `skills_app` tests (hardened Typer + FORCE_COLOR=1 ANSI-free JSON)
# ---------------------------------------------------------------------------


def test_skills_cli_hardening_and_all_subcommands_with_force_color(tmp_path: Path) -> None:
    assert skills_app.pretty_exceptions_enable is False
    assert skills_app.pretty_exceptions_show_locals is False
    assert skills_app.rich_markup_mode is None

    env = {"FORCE_COLOR": "1", "CLICOLOR_FORCE": "1"}

    # 1. validate (OK + FAIL + symlink PATH_SAFETY + text mode)
    good_dir = tmp_path / "cli-skill"
    _write_clean_skill_dir(good_dir)
    res_val_json = RUNNER.invoke(
        skills_app, ["validate", str(good_dir), "--profile", "portable", "-f", "json"], env=env
    )
    assert res_val_json.exit_code == 0
    assert ANSI_ESCAPE_RE.search(res_val_json.stdout) is None
    val_payload = json.loads(res_val_json.stdout)
    assert val_payload["ok"] is True
    assert val_payload["skill_name"] == "cli-skill"

    res_val_txt = RUNNER.invoke(skills_app, ["validate", str(good_dir)], env=env)
    assert res_val_txt.exit_code == 0

    bad_dir = tmp_path / "bad-cli-skill"
    bad_dir.mkdir()
    res_val_fail = RUNNER.invoke(skills_app, ["validate", str(bad_dir), "-f", "json"], env=env)
    assert res_val_fail.exit_code == int(ExitCode.VALIDATION)
    assert ANSI_ESCAPE_RE.search(res_val_fail.stdout) is None
    assert json.loads(res_val_fail.stdout)["ok"] is False

    res_val_fail_txt = RUNNER.invoke(skills_app, ["validate", str(bad_dir)], env=env)
    assert res_val_fail_txt.exit_code == int(ExitCode.VALIDATION)

    sym_root = tmp_path / "sym-cli-skill"
    sym_root.symlink_to(good_dir)
    res_val_sym = RUNNER.invoke(skills_app, ["validate", str(sym_root), "-f", "json"], env=env)
    assert res_val_sym.exit_code == int(ExitCode.PATH_SAFETY)
    assert ANSI_ESCAPE_RE.search(res_val_sym.stdout) is None

    # 2. compile + hook trust denial (exit 6) + --allow-bundled-hooks (exit 0) + check (exit 10 -> 0 -> 10)
    bundle = SkillBundle(
        name=RawKebabSlug("cli-bundle"),
        skills=(_rich_skill_template(with_hooks=True),),
    )
    spec_path = tmp_path / "skills-bundle.json"
    spec_path.write_text(
        json.dumps(bundle.model_dump(mode="json", by_alias=True), indent=2), encoding="utf-8"
    )
    out_dir = tmp_path / "compiled-out"

    res_denied = RUNNER.invoke(
        skills_app,
        ["compile", str(spec_path), "-o", str(out_dir), "-t", "claude", "-f", "json"],
        env=env,
    )
    assert res_denied.exit_code == int(ExitCode.TRUST_DENIED)
    assert ANSI_ESCAPE_RE.search(res_denied.stdout) is None
    assert json.loads(res_denied.stdout)["reason_code"] == ReasonCode.HOOK_TRUST_REQUIRED.value

    # check against non-existent out_dir returns ExitCode.DRIFT (10) WITHOUT creating out_dir!
    res_check_missing = RUNNER.invoke(
        skills_app,
        [
            "check",
            str(spec_path),
            "-o",
            str(out_dir),
            "-t",
            "claude,codex",
            "--allow-bundled-hooks",
            "-f",
            "json",
        ],
        env=env,
    )
    assert res_check_missing.exit_code == int(ExitCode.DRIFT)
    assert not out_dir.exists()
    assert ANSI_ESCAPE_RE.search(res_check_missing.stdout) is None
    assert json.loads(res_check_missing.stdout)["exit_code"] == 10

    res_compile = RUNNER.invoke(
        skills_app,
        [
            "compile",
            str(spec_path),
            "-o",
            str(out_dir),
            "-t",
            "claude,codex,copilot,antigravity,kimi",
            "--allow-bundled-hooks",
            "-f",
            "json",
        ],
        env=env,
    )
    assert res_compile.exit_code == 0
    assert ANSI_ESCAPE_RE.search(res_compile.stdout) is None
    comp_payload = json.loads(res_compile.stdout)
    assert comp_payload["ok"] is True
    assert len(comp_payload["write_report"]["written"]) >= 6

    # Text compile (idempotent unchanged pass) + clean check (JSON & text).
    res_compile_txt = RUNNER.invoke(
        skills_app,
        ["compile", str(spec_path), "-o", str(out_dir), "-t", "codex"],
        env=env,
    )
    assert res_compile_txt.exit_code == 0

    res_check_ok = RUNNER.invoke(
        skills_app,
        ["check", str(spec_path), "-o", str(out_dir), "-t", "codex", "-f", "json"],
        env=env,
    )
    assert res_check_ok.exit_code == 0
    assert json.loads(res_check_ok.stdout)["drifts"] == []

    res_check_ok_txt = RUNNER.invoke(
        skills_app, ["check", str(spec_path), "-o", str(out_dir), "-t", "codex"], env=env
    )
    assert res_check_ok_txt.exit_code == 0

    # Mutate file -> text check returns exit 10.
    (out_dir / "codex" / "skills" / "code-review-helper" / "SKILL.md").write_text(
        "mutated\n", encoding="utf-8"
    )
    res_check_drift_txt = RUNNER.invoke(
        skills_app, ["check", str(spec_path), "-o", str(out_dir), "-t", "codex"], env=env
    )
    assert res_check_drift_txt.exit_code == int(ExitCode.DRIFT)

    # 3. inspect (JSON & text + error)
    res_inspect = RUNNER.invoke(
        skills_app,
        ["inspect", str(spec_path), "-t", "codex,kimi", "-f", "json"],
        env=env,
    )
    assert res_inspect.exit_code == 0
    assert ANSI_ESCAPE_RE.search(res_inspect.stdout) is None
    insp_payload = json.loads(res_inspect.stdout)
    assert insp_payload["bundle"] == "cli-bundle"
    assert insp_payload["skills"][0]["has_sidecar"] is True

    res_inspect_txt = RUNNER.invoke(skills_app, ["inspect", str(spec_path), "-t", "codex"], env=env)
    assert res_inspect_txt.exit_code == 0

    res_inspect_bad = RUNNER.invoke(
        skills_app, ["inspect", str(spec_path), "-t", "ntm", "-f", "json"], env=env
    )
    assert res_inspect_bad.exit_code == int(ExitCode.VALIDATION)

    # 4. pack (dir -> zip JSON, spec -> tar.gz text, invalid format error, symlink error)
    zip_out = tmp_path / "dist" / "skill.zip"
    res_pack_zip = RUNNER.invoke(
        skills_app,
        ["pack", str(good_dir), "-o", str(zip_out), "--archive-format", "zip", "-f", "json"],
        env=env,
    )
    assert res_pack_zip.exit_code == 0
    assert ANSI_ESCAPE_RE.search(res_pack_zip.stdout) is None
    assert zip_out.is_file()
    assert json.loads(res_pack_zip.stdout)["archive_format"] == "zip"

    tgz_out = tmp_path / "dist" / "skill.tar.gz"
    res_pack_tgz = RUNNER.invoke(
        skills_app,
        ["pack", str(spec_path), "-o", str(tgz_out), "--archive-format", "tar.gz", "-t", "codex"],
        env=env,
    )
    assert res_pack_tgz.exit_code == 0
    assert tgz_out.is_file()

    res_pack_bad_fmt = RUNNER.invoke(
        skills_app,
        ["pack", str(good_dir), "-o", str(zip_out), "--archive-format", "rar", "-f", "json"],
        env=env,
    )
    assert res_pack_bad_fmt.exit_code == int(ExitCode.VALIDATION)

    res_pack_sym = RUNNER.invoke(
        skills_app, ["pack", str(sym_root), "-o", str(zip_out), "-f", "json"], env=env
    )
    assert res_pack_sym.exit_code == int(ExitCode.PATH_SAFETY)

    # 5. schema (stdout JSON + -o confined file)
    for scope_val in ("bundle", "template", "apm-manifest", "apm-lock", "apm-exports"):
        res_schema = RUNNER.invoke(skills_app, ["schema", "--scope", scope_val], env=env)
        assert res_schema.exit_code == 0
        assert ANSI_ESCAPE_RE.search(res_schema.stdout) is None
        parsed_schema = json.loads(res_schema.stdout)
        assert parsed_schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"

    schema_file = tmp_path / "schemas" / "bundle.schema.json"
    res_schema_out = RUNNER.invoke(
        skills_app, ["schema", "--scope", "bundle", "-o", str(schema_file)], env=env
    )
    assert res_schema_out.exit_code == 0
    assert schema_file.is_file()

    # Direct helper checks for target/format parsing and package re-exports.
    assert parse_skill_targets("agy, agent-skills, claude, claude") == (
        HarnessId.ANTIGRAVITY,
        HarnessId.AGENT_SKILLS,
        HarnessId.CLAUDE,
    )
    assert parse_skill_targets("  ") is None
    assert parse_archive_format("ZIP") == "zip"
    assert parse_archive_format("tar.gz") == "tar.gz"
    assert hasattr(shell_skills_pkg, "pack_skill_artifacts")
    _ = pack_skill_artifacts(
        compile_skill_bundle(
            SkillBundle(name=RawKebabSlug("p"), skills=(_rich_skill_template(),))
        ).artifacts
    )
    _ = pack_skill_entries((ArchiveEntry(rel_path=RawSafeRelPath("SKILL.md"), payload=b"# ok\n"),))


# ---------------------------------------------------------------------------
# 7. Additional branch coverage for hooks, archives, loaders, compiler, CLI
# ---------------------------------------------------------------------------


def test_claude_minimal_and_async_hook_branches_and_compiler_target_filtering() -> None:
    minimal_rules = (
        HookRule(
            event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.PRE_TOOL_USE),
            handler=CommandHook(
                kind="command",
                command=RawMcpCommandStr("scripts/lint.sh"),
                args=(RawMcpArgStr("--fast"),),
                **{"async": True},
            ),
            fail_closed=False,
        ),
        HookRule(
            event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.POST_TOOL_USE),
            handler=HttpHook(kind="http", url="https://hooks.example.test/ping"),
        ),
        HookRule(
            event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.STOP),
            handler=AgentHook(kind="agent", prompt="Summarize changes."),
        ),
    )
    minimal_tpl = SkillTemplate(
        frontmatter=SkillFrontmatterSpec(
            name=RawSpecSkillName("minimal-hooks"),
            description="Minimal Claude extension coverage.",
        ),
        body=MarkdownRoleBody(kind="markdown", markdown="# Minimal"),
        claude_ext=ClaudeSkillExtension(hooks=minimal_rules, background=False),
        copilot_ext=CopilotSkillExtension(),
        kimi_ext=KimiSkillExtension(),
        targets=(HarnessId.CLAUDE, HarnessId.COPILOT, HarnessId.KIMI),
    )
    bundle = SkillBundle(name=RawKebabSlug("min-bundle"), skills=(minimal_tpl,))
    filtered = compile_skill_bundle(
        bundle,
        targets=(HarnessId.CLAUDE, HarnessId.COPILOT, HarnessId.KIMI),
        trust=mint_operator_trust_context(trust_bundled_hooks=True),
        scope=ProjectScope(kind="project"),
    )
    claude_md = next(
        art
        for art in filtered.artifacts
        if str(art.rel_path) == "claude/skills/minimal-hooks/SKILL.md"
    )
    claude_fm = _parse_emitted_frontmatter(claude_md.content)
    _validate_against_schema(claude_fm, "claude/skill-frontmatter.derived.schema.json")
    assert any("background" in w for w in filtered.warnings)

    # Filtered target subset intersects template.targets cleanly.
    only_kimi = compile_skill_bundle(bundle, targets=(HarnessId.KIMI,))
    assert len(only_kimi.artifacts) == 1
    assert only_kimi.artifacts[0].target is HarnessId.KIMI


def test_archive_header_edge_cases_tar_dirs_and_midstream_bomb_guard() -> None:
    fake_fs = InMemoryFilesystemFake()
    dest = fake_fs.open_root(Path("/virtual/dest"), writable=True)
    try:
        # Tar directory entry (valid + forbidden hooks/ dir) and non-zero ZIP dir payload.
        t_dir = tarfile.TarInfo("references/")
        t_dir.type = tarfile.DIRTYPE
        t_file = tarfile.TarInfo("references/a.md")
        res = unpack_skill_archive(
            _make_raw_targz([(t_dir, None), (t_file, b"# A\n")]),
            dest,
            archive_format="tar.gz",
            fs=fake_fs,
        )
        assert res.written == (RawSafeRelPath("references/a.md"),)

        bad_t_dir = tarfile.TarInfo("hooks/")
        bad_t_dir.type = tarfile.DIRTYPE
        with pytest.raises(DomainError) as td_err:
            _ = unpack_skill_archive(
                _make_raw_targz([(bad_t_dir, None)]), dest, archive_format="tar.gz", fs=fake_fs
            )
        assert td_err.value.exit_code is ExitCode.POLICY

        # ZIP directory with non-zero payload rejected.
        bad_z_dir = zipfile.ZipInfo("references/")
        bad_z_dir.external_attr = (stat.S_IFDIR | 0o755) << 16
        with pytest.raises(DomainError) as zd_err:
            _ = unpack_skill_archive(
                _make_raw_zip([(bad_z_dir, b"not-empty")]), dest, archive_format="zip", fs=fake_fs
            )
        assert zd_err.value.exit_code is ExitCode.VALIDATION

        # Tamper local header filename only (central dir stays intact) -> mismatch error.
        base_zip = bytearray(_make_raw_zip([(zipfile.ZipInfo("SKILL.md"), b"ok\n")]))
        idx = base_zip.index(b"SKILL.md")
        base_zip[idx : idx + 8] = b"OTHER.md"
        with pytest.raises(DomainError) as fn_err:
            _ = unpack_skill_archive(bytes(base_zip), dest, archive_format="zip", fs=fake_fs)
        assert fn_err.value.exit_code is ExitCode.VALIDATION

        # Local-header-only encryption bit set -> ExitCode.POLICY.
        enc_lfh = bytearray(_make_raw_zip([(zipfile.ZipInfo("SKILL.md"), b"ok\n")]))
        enc_lfh[6] |= 0x01
        with pytest.raises(DomainError) as lfh_enc_err:
            _ = unpack_skill_archive(bytes(enc_lfh), dest, archive_format="zip", fs=fake_fs)
        assert lfh_enc_err.value.exit_code is ExitCode.POLICY

        # Corrupt ZIP local header signature -> ExitCode.VALIDATION.
        bad_sig = bytearray(_make_raw_zip([(zipfile.ZipInfo("SKILL.md"), b"ok\n")]))
        bad_sig[0:4] = b"XXXX"
        with pytest.raises(DomainError) as sig_err:
            _ = unpack_skill_archive(bytes(bad_sig), dest, archive_format="zip", fs=fake_fs)
        assert sig_err.value.exit_code is ExitCode.VALIDATION

        # Mid-stream bomb: read_bounded_stream halts BEFORE full allocation even if header lies!
        from artagon_agent_gen.shell.skills._archive_checks import read_bounded_stream

        with pytest.raises(DomainError) as stream_err:
            _ = read_bounded_stream(io.BytesIO(b"Z" * 100_000), remaining_budget=1024)
        assert stream_err.value.exit_code is ExitCode.POLICY
    finally:
        fake_fs.close_root(dest)


def test_loaders_and_cli_remaining_error_branches(tmp_path: Path) -> None:
    # Non-UTF-8 spec file.
    bad_utf8 = tmp_path / "bad.yaml"
    bad_utf8.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(DomainError) as utf_err:
        _ = load_skill_bundle(bad_utf8)
    assert utf_err.value.reason_code is ReasonCode.SCHEMA_PARSE_ERROR

    # Non-ASCII SpecSkillName single template cannot auto-wrap as KebabSlug SkillBundle.
    unicode_tpl = tmp_path / "unicode.json"
    unicode_tpl.write_text(
        json.dumps(
            {
                "frontmatter": {
                    "name": "caf\u00e9",
                    "description": "Valid Tier-1 spec name only.",
                },
                "body": {"kind": "markdown", "markdown": "# Cafe"},
            }
        ),
        encoding="utf-8",
    )
    loaded_tpl = load_skill_template(unicode_tpl)
    assert str(loaded_tpl.frontmatter.name) == "caf\u00e9"
    with pytest.raises(DomainError) as wrap_err:
        _ = load_skill_bundle(unicode_tpl)
    assert wrap_err.value.exit_code is ExitCode.VALIDATION

    # Missing file inside load_skill_bundle_from_root.
    fake_fs = InMemoryFilesystemFake()
    vroot = fake_fs.open_root(Path("/virtual/specs"), writable=False)
    try:
        with pytest.raises(DomainError) as root_miss_err:
            _ = load_skill_bundle_from_root(vroot, RawSafeRelPath("absent.yaml"), fake_fs)
        assert root_miss_err.value.exit_code is ExitCode.IO_CONFIG
    finally:
        fake_fs.close_root(vroot)

    # Hardlink error propagates cleanly out of check_skill_bundle.
    hl_fs = InMemoryFilesystemFake()
    hl_path = Path("/virtual/hl")
    hl_fs.add_hardlink(hl_path, "skills/code-review-helper/SKILL.md", b"# hl\n")
    hl_root = hl_fs.open_root(hl_path, writable=False)
    try:
        compiled = compile_skill_bundle(
            SkillBundle(name=RawKebabSlug("hl"), skills=(_rich_skill_template(),))
        )
        with pytest.raises(DomainError) as hl_err:
            _ = check_skill_bundle(compiled, hl_root, hl_fs)
        assert hl_err.value.reason_code is ReasonCode.HARDLINK_REJECTED
    finally:
        hl_fs.close_root(hl_root)

    # CLI check error path (unknown target) and schema -o error path (symlink target).
    res_check_err = RUNNER.invoke(
        skills_app, ["check", str(tmp_path / "absent.yaml"), "-f", "json"]
    )
    assert res_check_err.exit_code == int(ExitCode.IO_CONFIG)

    sym_dir = tmp_path / "sym-out-dir"
    target_dir = tmp_path / "real-out-dir"
    target_dir.mkdir()
    sym_dir.symlink_to(target_dir)
    res_schema_sym = RUNNER.invoke(
        skills_app,
        ["schema", "--scope", "bundle", "-o", str(sym_dir / "out.json"), "-f", "json"],
    )
    assert res_schema_sym.exit_code == int(ExitCode.PATH_SAFETY)

    # parse_skill_targets rejects unknown harness and empty tokens cleanly.
    with pytest.raises(DomainError) as unk_err:
        _ = parse_skill_targets("not-a-real-harness")
    assert unk_err.value.reason_code is ReasonCode.UNKNOWN_TARGET
    assert parse_skill_targets(" , , ") is None

    # ApmManifest with legacy single target + includes="auto" + no devDependencies/scripts.
    minimal_manifest = ApmManifest(
        name=RawPortableSkillName("legacy-pkg"),
        version="0.1.0",
        target="agent-skills",
        includes="auto",
    )
    m_art = emit_apm_manifest(minimal_manifest)
    (tmp_path / "legacy-apm.yml").write_bytes(m_art.content)
    assert load_apm_manifest(tmp_path / "legacy-apm.yml") == minimal_manifest

    # Validator handles YAML lists, floats, and missing skills cleanly.
    yaml_fs = InMemoryFilesystemFake()
    yroot = Path("/virtual/yaml-edge")
    yaml_fs.add_file(
        yroot,
        "SKILL.md",
        (
            b"---\n"
            b"name: yaml-edge\n"
            b"description: Tests YAML value freezing.\n"
            b"allowed-tools:\n"
            b"  - Read\n"
            b"  - Grep\n"
            b"custom_num: 1.5\n"
            b"---\n\n"
            b"# Edge\n"
        ),
    )
    rep = validate_skill_dir(yroot, profile=SkillComplianceProfile.PORTABLE, fs=yaml_fs)
    assert rep.ok
    assert rep.has_code("unknown_frontmatter_key")
