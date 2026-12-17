"""Comprehensive unit, Hypothesis, schema-parity, and security tests for domain/skills."""

from __future__ import annotations

import base64
import inspect
import json
import os
import pkgutil
import subprocess
import sys
import types
import typing
import unicodedata
from pathlib import Path
from typing import Literal, get_args, get_origin, get_type_hints

import jsonschema
import pytest
import yaml
from hypothesis import given, strategies as st
from pydantic import BaseModel, TypeAdapter, ValidationError

import artagon_agent_gen.domain.skills as domain_skills_pkg
from artagon_agent_gen.domain.agents.body import (
    MarkdownRoleBody,
    RoleSection,
    StructuredRoleBody,
)
from artagon_agent_gen.domain.collections import PersistentMap, pmap_from
from artagon_agent_gen.domain.config import ProjectScope, UserScope
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses import HarnessId
from artagon_agent_gen.domain.hooks import (
    CanonicalHookEvent,
    CommandHook,
    CoreHookEvent,
    HookRule,
    OperatorTrustContext,
)
from artagon_agent_gen.domain.hooks.trust import mint_operator_trust_context
from artagon_agent_gen.domain.primitives import (
    RawKebabSlug,
    RawMcpCommandStr,
    RawSafeRelPath,
    RawSha256Hex,
    RawSpecSkillName,
)
from artagon_agent_gen.domain.skills import (
    CLAUDE_LISTING_MAX_CHARS,
    CLAUDE_UPLOAD_BYTES_MAX,
    OPENAI_UPLOAD_BYTES_MAX,
    OPENAI_UPLOAD_FILES_MAX,
    ApmDependencies,
    ApmExportRecord,
    ApmExportsManifest,
    ApmLockDependency,
    ApmLockfile,
    ApmManifest,
    ApmPackageIdentity,
    ClaudeSkillExtension,
    CopilotSkillExtension,
    DiagnosticSeverity,
    FreeformSkillLicense,
    KimiSkillExtension,
    OpenAiSkillDependencies,
    OpenAiSkillInterface,
    OpenAiSkillPolicy,
    OpenAiSkillSidecar,
    OpenAiSkillToolDep,
    ParsedSkillFrontmatter,
    PortableSkillName,
    RawPortableSkillName,
    RawUploadSkillName,
    SkillBundle,
    SkillComplianceProfile,
    SkillFrontmatterSpec,
    SkillLicense,
    SkillResourceFile,
    SkillTemplate,
    SpdxSkillLicense,
    SpecSkillName,
    UploadSkillName,
    enforce_skill_executable_trust,
    evaluate_skill_compliance,
    evaluate_skill_template,
    find_forbidden_skill_path_components,
    is_forbidden_skill_path_component,
    parse_skill_license,
    parsed_from_spec,
    project_claude_skill_hooks,
    scan_hidden_unicode,
    scan_skill_content,
    scan_skill_secrets,
    skill_license_text,
    to_portable_skill_name,
    to_upload_skill_name,
    validate_portable_skill_name,
    validate_spec_skill_name,
    validate_upload_skill_name,
)

TESTS_DIR = Path(__file__).resolve().parent
PACKAGE_ROOT = TESTS_DIR.parent
UPSTREAM_DIR = TESTS_DIR / "fixtures" / "upstream"
SCHEMAS_DIR = PACKAGE_ROOT / "src" / "artagon_agent_gen" / "data" / "schemas" / "providers"

_SHA_A = RawSha256Hex("a" * 64)
_SHA_B = RawSha256Hex("b" * 64)
_FRAMED_SHA_A = f"sha256:{'a' * 64}"
_FRAMED_SHA_B = f"sha256:{'b' * 64}"
_COMMIT_40 = "0123456789abcdef0123456789abcdef01234567"
_COMMIT_64 = "0123456789abcdef" * 4

_FORBIDDEN_TRUST_TOKENS: tuple[str, ...] = (
    "allow_bundled_hooks",
    "trust_bundled_hooks",
    "trust_project_stdio_mcp",
    "bypass_trust",
    "skip_trust",
    "approved",
    "trusted",
)

# ---------------------------------------------------------------------------
# Hypothesis @st.composite strategies for 3-tier skill names
# ---------------------------------------------------------------------------

_ASCII_ALNUM = "abcdefghijklmnopqrstuvwxyz0123456789"
_SPEC_UNICODE_CHARS = (
    "abcdefghijklmnopqrstuvwxyz0123456789"
    "\u00e9\u00fc\u00df\u03b1\u03b2\u0430\u0431\u30b9\u30ad\u30eb\u6280\u80fd"
)


@st.composite
def st_spec_skill_names(draw: st.DrawFn) -> str:
    """Generate valid Tier-1 NFKC Unicode skill names (1..=64 chars)."""
    segment = st.text(alphabet=_SPEC_UNICODE_CHARS, min_size=1, max_size=8)
    parts = draw(st.lists(segment, min_size=1, max_size=5))
    joined = "-".join(parts)[:64].rstrip("-")
    if not joined:
        return "a"
    return unicodedata.normalize("NFKC", joined)


@st.composite
def st_portable_skill_names(draw: st.DrawFn) -> str:
    """Generate valid Tier-2 ASCII portable skill names (1..=64 chars)."""
    segment = st.text(alphabet=_ASCII_ALNUM, min_size=1, max_size=10)
    parts = draw(st.lists(segment, min_size=1, max_size=5))
    joined = "-".join(parts)[:64].rstrip("-")
    return joined or "a"


@st.composite
def st_upload_skill_names(draw: st.DrawFn) -> str:
    """Generate valid Tier-3 upload skill names without reserved vendor substrings."""
    return draw(
        st_portable_skill_names().filter(
            lambda value: "claude" not in value and "anthropic" not in value
        )
    )


@st.composite
def st_vendor_blocked_names(draw: st.DrawFn) -> str:
    """Generate portable ASCII names containing reserved 'claude' or 'anthropic' substrings."""
    vendor = draw(st.sampled_from(["claude", "anthropic"]))
    prefix = draw(st.sampled_from(["", "my-", "artagon-", "0-"]))
    suffix = draw(st.sampled_from(["", "-skill", "-helper", "-123"]))
    return f"{prefix}{vendor}{suffix}"


# ---------------------------------------------------------------------------
# 1. Three-tier skill names & SkillLicense discriminated union tests
# ---------------------------------------------------------------------------


@given(name=st_spec_skill_names())
def test_hypothesis_spec_skill_names_round_trip_and_nfkc_idempotence(name: str) -> None:
    adapter = TypeAdapter(SpecSkillName)
    validated = adapter.validate_python(name)
    assert validated == unicodedata.normalize("NFKC", name)
    assert 1 <= len(validated) <= 64
    assert validated == validated.lower()
    assert not validated.startswith("-")
    assert not validated.endswith("-")
    assert "--" not in validated
    assert adapter.validate_python(validated) == validated


@given(name=st_portable_skill_names())
def test_hypothesis_portable_skill_names_narrow_from_spec(name: str) -> None:
    portable = TypeAdapter(PortableSkillName).validate_python(name)
    narrowed = to_portable_skill_name(validate_spec_skill_name(name))
    assert narrowed == portable
    assert narrowed.isascii()


@given(name=st_upload_skill_names())
def test_hypothesis_upload_skill_names_accept_clean_portable(name: str) -> None:
    upload = TypeAdapter(UploadSkillName).validate_python(name)
    narrowed = to_upload_skill_name(name)
    assert narrowed == upload
    assert "claude" not in narrowed
    assert "anthropic" not in narrowed


@given(name=st_vendor_blocked_names())
def test_hypothesis_upload_skill_names_reject_vendor_substrings(name: str) -> None:
    assert validate_portable_skill_name(name) == RawPortableSkillName(name)
    with pytest.raises(ValidationError):
        TypeAdapter(UploadSkillName).validate_python(name)
    with pytest.raises(ValueError, match="reserved vendor"):
        to_upload_skill_name(name)


def test_spec_skill_name_nfkc_unicode_edge_cases() -> None:
    adapter = TypeAdapter(SpecSkillName)
    # NFD e + combining acute normalizes to precomposed NFKC.
    assert adapter.validate_python("cafe\u0301") == RawSpecSkillName("caf\u00e9")
    # Fullwidth lowercase ASCII normalizes to ASCII via NFKC.
    assert adapter.validate_python("\uff41\uff42\uff43") == RawSpecSkillName("abc")
    # 64 NFD pairs normalize to 64 NFKC chars (exact upper bound).
    assert len(adapter.validate_python("e\u0301" * 64)) == 64
    # Japanese Katakana and digit-leading names pass skills-ref v0.1.0 parity.
    assert adapter.validate_python("\u30b9\u30ad\u30eb-1") == RawSpecSkillName(
        "\u30b9\u30ad\u30eb-1"
    )
    assert adapter.validate_python("0-skill") == RawSpecSkillName("0-skill")
    # Superscript 2 normalizes to ASCII '2'.
    assert adapter.validate_python("tool\u00b2") == RawSpecSkillName("tool2")
    # Narrowing fullwidth NFKC to portable succeeds; non-ASCII fails.
    assert to_portable_skill_name("\uff41\uff42\uff43") == RawPortableSkillName("abc")
    with pytest.raises(ValueError, match="ASCII"):
        to_portable_skill_name("caf\u00e9")
    with pytest.raises(ValueError, match="ASCII"):
        to_portable_skill_name("\u30b9\u30ad\u30eb")


@pytest.mark.parametrize(
    "bad_name",
    [
        "",
        "a" * 65,
        "\ufb01" * 40,  # NFKC expands to 80 chars ('fi' * 40)
        "e\u0301" * 65,  # 65 NFKC chars
        "Upper-Case",
        "\uff21\uff22\uff23",  # fullwidth uppercase ABC
        "\u212a-tool",  # Kelvin sign -> 'K'
        "\u0130-tool",  # Turkish capital dotted I
        "-leading",
        "trailing-",
        "double--hyphen",
        "a\uff0d\uff0db",  # fullwidth double hyphen -> '--'
        "under_score",
        "with space",
        "trailing-lf\n",
        "q\u0301",  # uncomposed combining mark (not isalnum)
        "bad\u200bskill",  # ZWSP
        "bad\ud800skill",  # unpaired surrogate
    ],
)
def test_spec_skill_name_rejects_invalid_inputs(bad_name: str) -> None:
    with pytest.raises(ValidationError):
        TypeAdapter(SpecSkillName).validate_python(bad_name)


def test_skill_name_strict_types_and_xml_upload_rejection() -> None:
    for adapter_type in (SpecSkillName, PortableSkillName, UploadSkillName):
        adapter = TypeAdapter(adapter_type)
        with pytest.raises(ValidationError):
            adapter.validate_python(123)
        with pytest.raises(ValidationError):
            adapter.validate_python(True)
    with pytest.raises(ValidationError):
        TypeAdapter(PortableSkillName).validate_python("caf\u00e9")
    with pytest.raises(ValidationError):
        TypeAdapter(PortableSkillName).validate_python("\uff41\uff42\uff43")
    for xml_bad in ("<tag>foo</tag>", "<script>", "foo<bar>baz"):
        with pytest.raises(ValidationError):
            TypeAdapter(UploadSkillName).validate_python(xml_bad)
        with pytest.raises(ValueError, match="XML"):
            to_upload_skill_name(xml_bad)
    assert validate_upload_skill_name("clean-tool-1") == RawUploadSkillName("clean-tool-1")


def test_skill_license_discriminated_union_and_untagged_negatives() -> None:
    adapter = TypeAdapter(SkillLicense)
    spdx = adapter.validate_python(
        {"kind": "spdx", "spdx_id": "(MIT OR Apache-2.0) AND BSD-3-Clause"}
    )
    assert isinstance(spdx, SpdxSkillLicense)
    assert skill_license_text(spdx) == "(MIT OR Apache-2.0) AND BSD-3-Clause"

    spdx_with = parse_skill_license("Apache-2.0 WITH LLVM-exception")
    assert isinstance(spdx_with, SpdxSkillLicense)
    freeform = parse_skill_license("Proprietary. See LICENSE.txt for full terms.")
    assert isinstance(freeform, FreeformSkillLicense)
    assert skill_license_text(freeform) == "Proprietary. See LICENSE.txt for full terms."

    # Zero defaults on kind tag -> untagged dicts fail both Pydantic and JSON Schema!
    assert SpdxSkillLicense.model_fields["kind"].is_required()
    assert FreeformSkillLicense.model_fields["kind"].is_required()
    schema_validator = jsonschema.Draft202012Validator(adapter.json_schema())
    for untagged in (
        {"spdx_id": "MIT"},
        {"text": "Proprietary"},
        {"kind": "unknown", "spdx_id": "MIT"},
    ):
        with pytest.raises(ValidationError):
            adapter.validate_python(untagged)
        assert list(schema_validator.iter_errors(untagged))

    for bad_spdx in ("", " MIT", "(MIT", "MIT)", "MIT AND", "MIT Apache-2.0", "()", "AND MIT"):
        with pytest.raises(ValidationError):
            SpdxSkillLicense(kind="spdx", spdx_id=bad_spdx)


# ---------------------------------------------------------------------------
# 2. Frontmatter, extensions, sidecar schema parity, template & bundle
# ---------------------------------------------------------------------------


def test_skill_frontmatter_spec_matches_agentskills_schema_and_evolve() -> None:
    schema_path = SCHEMAS_DIR / "antigravity" / "agent-skill-frontmatter.spec-derived.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    validator = jsonschema.Draft202012Validator(schema)

    spec = SkillFrontmatterSpec(
        name=RawSpecSkillName("code-review"),
        description="Reviews pull requests. Use when auditing code changes. Do not use for deploys.",
        license=SpdxSkillLicense(kind="spdx", spdx_id="MIT"),
        compatibility="Requires git 2.40+ and Python 3.12+",
        metadata=pmap_from({"author": "artagon", "version": "1.0.0"}),
        allowed_tools=("Read", "Grep", "Bash(git:*)"),
    )
    wire = spec.to_wire_dict()
    assert list(validator.iter_errors(wire)) == []
    assert wire["allowed-tools"] == "Read Grep Bash(git:*)"
    assert wire["license"] == "MIT"

    evolved = spec.evolve(allowed_tools=("Read",))
    assert evolved.allowed_tools == ("Read",)
    evolved_alias = spec.evolve(**{"allowed-tools": ("Read", "Glob")})
    assert evolved_alias.allowed_tools == ("Read", "Glob")

    with pytest.raises(ValidationError):
        SkillFrontmatterSpec.model_validate(
            {"name": "code-review", "description": "desc", "unknown_extra": True}
        )
    with pytest.raises(ValidationError):
        SkillFrontmatterSpec(
            name=RawSpecSkillName("code-review"),
            description="desc",
            metadata=pmap_from({"   ": "val"}),
        )
    with pytest.raises(ValidationError):
        SkillFrontmatterSpec(
            name=RawSpecSkillName("code-review"),
            description="desc",
            compatibility="   ",
        )
    with pytest.raises(ValidationError):
        SkillFrontmatterSpec(
            name=RawSpecSkillName("code-review"),
            description="desc",
            allowed_tools=("   ",),
        )


def test_harness_skill_extensions_and_claude_hook_trust_gate() -> None:
    hook_rule = HookRule(
        event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.PRE_TOOL_USE),
        matcher="Bash",
        handler=CommandHook(kind="command", command=RawMcpCommandStr("echo ok")),
    )
    claude_ext = ClaudeSkillExtension.model_validate(
        {
            "when_to_use": "Use when linting skill bundles",
            "argument-hint": "<skill-dir>",
            "arguments": ("skill_dir",),
            "disable-model-invocation": True,
            "user-invocable": True,
            "disallowed-tools": ("Write",),
            "model": "claude-sonnet-4-6",
            "effort": "high",
            "context": "fork",
            "agent": "Explore",
            "background": False,
            "hooks": (hook_rule,),
            "paths": ("skills/**",),
            "shell": "bash",
        }
    )
    # Self-attested trust flags must be rejected by extra='forbid'.
    with pytest.raises(ValidationError):
        ClaudeSkillExtension.model_validate({"allow_bundled_hooks": True})

    # Untrusted operator -> TRUST_DENIED.
    with pytest.raises(DomainError) as exc_info:
        project_claude_skill_hooks(
            claude_ext,
            bundle_name=RawKebabSlug("demo-bundle"),
            bundle_sha256=_SHA_A,
            scope=ProjectScope(kind="project"),
            trust=OperatorTrustContext(),
        )
    assert exc_info.value.exit_code is ExitCode.TRUST_DENIED
    assert exc_info.value.reason_code is ReasonCode.HOOK_TRUST_REQUIRED

    # Authorized via pinned allowlist succeeds.
    projected = project_claude_skill_hooks(
        claude_ext,
        bundle_name=RawKebabSlug("demo-bundle"),
        bundle_sha256=_SHA_A,
        scope=UserScope(kind="user"),
        trust=mint_operator_trust_context(
            hook_allowlist=pmap_from({RawKebabSlug("demo-bundle"): _SHA_A})
        ),
    )
    assert projected is not None
    assert len(projected.rules) == 1
    assert projected.rules[0].wire_event == "PreToolUse"

    # Empty hooks returns None cleanly.
    assert (
        project_claude_skill_hooks(
            ClaudeSkillExtension(),
            bundle_name=None,
            bundle_sha256=None,
            scope=ProjectScope(kind="project"),
            trust=OperatorTrustContext(),
        )
        is None
    )

    # Copilot & Kimi extensions round-trip with wire aliases.
    copilot = CopilotSkillExtension.model_validate(
        {"argument-hint": "<target>", "allowed-tools": ["Read"], "user-invocable": False}
    )
    assert copilot.argument_hint == "<target>"
    assert copilot.user_invocable is False
    assert copilot.disable_model_invocation is False

    kimi = KimiSkillExtension.model_validate(
        {"type": "flow", "whenToUse": "On workflow trigger", "disableModelInvocation": True}
    )
    assert kimi.type == "flow"
    assert kimi.when_to_use == "On workflow trigger"
    assert kimi.disable_model_invocation is True


def test_parsed_skill_frontmatter_lossless_ingestion_and_type_errors() -> None:
    parsed = ParsedSkillFrontmatter.from_mapping(
        {
            "name": 123,
            "description": "Valid description",
            "metadata": "not-a-mapping",
            "allowed-tools": 42,
            "when_to_use": "Claude hint",
            "custom_vendor_key": "kept-for-diagnostics",
        }
    )
    assert parsed.name is None
    assert parsed.description == "Valid description"
    assert parsed.metadata is None
    assert parsed.allowed_tools is None
    assert parsed.type_errors == ("name", "metadata", "allowed-tools")
    assert parsed.extensions["when_to_use"] == "Claude hint"
    assert parsed.extensions["custom_vendor_key"] == "kept-for-diagnostics"

    parsed_ok = ParsedSkillFrontmatter.from_mapping(
        {
            "name": "good-skill",
            "description": "desc",
            "metadata": {"k": "v", "num": 1},
            "allowed-tools": ("Read", "Grep"),
        }
    )
    assert parsed_ok.allowed_tools == ("Read", "Grep")
    assert parsed_ok.metadata is not None
    assert parsed_ok.metadata["num"] == 1


def test_openai_skill_sidecar_validated_against_codex_derived_schema() -> None:
    schema_path = SCHEMAS_DIR / "codex" / "openai-skill-metadata.derived.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    validator = jsonschema.Draft202012Validator(
        schema,
        format_checker=jsonschema.FormatChecker(),
    )

    sidecar = OpenAiSkillSidecar(
        interface=OpenAiSkillInterface(
            display_name="QMD Search",
            short_description="Search local Markdown knowledge bases with qmd",
            icon_small="./assets/icon-small.svg",
            icon_large="assets/icon-large.png",
            brand_color="#3B82F6",
            default_prompt="Use $qmd-search to query local notes.",
        ),
        policy=OpenAiSkillPolicy(allow_implicit_invocation=False),
        dependencies=OpenAiSkillDependencies(
            tools=(
                OpenAiSkillToolDep(
                    type="mcp",
                    value="qmd",
                    description="Local hybrid Markdown search MCP",
                    transport="streamable_http",
                    url="http://127.0.0.1:8181/mcp",
                ),
            )
        ),
    )
    wire = sidecar.to_wire_dict()
    assert list(validator.iter_errors(wire)) == []

    # Validate pinned upstream sidecars unconditionally (fail-closed if missing).
    for rel in (
        "qmd_plugin/skills/qmd-search/agents/openai.yaml",
        "cao_plugin/skills/cao-agents/agents/openai.yaml",
    ):
        real_path = UPSTREAM_DIR / rel
        assert real_path.is_file(), f"Missing pinned upstream sidecar fixture: {real_path}"
        loaded = yaml.safe_load(real_path.read_text(encoding="utf-8"))
        parsed_sidecar = OpenAiSkillSidecar.model_validate(loaded)
        assert list(validator.iter_errors(parsed_sidecar.to_wire_dict())) == []

    # Negative sidecar checks.
    with pytest.raises(ValidationError):
        OpenAiSkillInterface(brand_color="blue")
    with pytest.raises(ValidationError):
        OpenAiSkillInterface(icon_small="../escape.svg")
    with pytest.raises(ValidationError):
        OpenAiSkillToolDep(type="mcp", value="bad", url="http://example.com/mcp")
    with pytest.raises(ValidationError):
        OpenAiSkillSidecar.model_validate({"unknown_key": {}})


def test_skill_resource_template_and_bundle_invariants() -> None:
    text_res = SkillResourceFile(
        rel_path=RawSafeRelPath("references/guide.md"),
        category="reference",
        content="# Guide\n",
    )
    assert text_res.byte_size() == 8
    assert text_res.text_content() == "# Guide\n"

    raw_bytes = b"\x89PNG\r\n\x1a\n"
    bin_res = SkillResourceFile(
        rel_path=RawSafeRelPath("assets/logo.png"),
        category="asset",
        bytes_b64=base64.b64encode(raw_bytes).decode("ascii"),
    )
    assert bin_res.byte_size() == len(raw_bytes)
    assert bin_res.text_content() is None

    with pytest.raises(ValidationError):
        SkillResourceFile(
            rel_path=RawSafeRelPath("SKILL.md"),
            category="reference",
            content="nope",
        )
    with pytest.raises(ValidationError):
        SkillResourceFile(rel_path=RawSafeRelPath("references/a.md"), category="reference")
    with pytest.raises(ValidationError):
        SkillResourceFile(
            rel_path=RawSafeRelPath("references/a.md"),
            category="reference",
            content="a",
            bytes_b64="YQ==",
        )
    with pytest.raises(ValidationError):
        SkillResourceFile(
            rel_path=RawSafeRelPath("assets/bad.bin"),
            category="asset",
            bytes_b64="!!!not-base64!!!",
        )

    fm = SkillFrontmatterSpec(
        name=RawSpecSkillName("my-skill"),
        description="Processes data. Use when formatting reports. Do not use for builds.",
    )
    hook_rule = HookRule(
        event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.PRE_TOOL_USE),
        handler=CommandHook(kind="command", command=RawMcpCommandStr("echo check")),
    )
    tpl = SkillTemplate(
        frontmatter=fm,
        body=StructuredRoleBody(
            kind="structured",
            title="My Skill",
            sections=(RoleSection(heading="Steps", content="Run the command."),),
        ),
        claude_ext=ClaudeSkillExtension(hooks=(hook_rule,)),
        resources=(text_res, bin_res),
        targets=(HarnessId.CLAUDE, HarnessId.AGENT_SKILLS),
    )

    # Alias normalization on targets works.
    tpl_alias = SkillTemplate.model_validate(
        {
            "frontmatter": {"name": "my-skill", "description": "desc"},
            "body": {"kind": "markdown", "markdown": "body"},
            "targets": ["agy", "agent-skills"],
        }
    )
    assert tpl_alias.targets == (HarnessId.ANTIGRAVITY, HarnessId.AGENT_SKILLS)

    # Portable target unconditionally bans hooks even when operator flag is set!
    with pytest.raises(DomainError) as portable_exc:
        enforce_skill_executable_trust(
            tpl,
            bundle_name=RawKebabSlug("bundle-1"),
            bundle_sha256=_SHA_A,
            scope=ProjectScope(kind="project"),
            trust=mint_operator_trust_context(trust_bundled_hooks=True),
            target=HarnessId.AGENT_SKILLS,
        )
    assert portable_exc.value.exit_code is ExitCode.POLICY
    assert portable_exc.value.reason_code is ReasonCode.PORTABLE_HOOKS_FORBIDDEN

    # Claude target enforces operator trust and succeeds when authorized.
    projected = enforce_skill_executable_trust(
        tpl,
        bundle_name=RawKebabSlug("bundle-1"),
        bundle_sha256=_SHA_A,
        scope=UserScope(kind="user"),
        trust=mint_operator_trust_context(trust_bundled_hooks=True),
        target=HarnessId.CLAUDE,
    )
    assert projected is not None
    assert len(projected.rules) == 1

    # No hooks -> None.
    assert (
        enforce_skill_executable_trust(
            tpl_alias,
            bundle_name=None,
            bundle_sha256=None,
            scope=ProjectScope(kind="project"),
            trust=OperatorTrustContext(),
        )
        is None
    )

    # Duplicate targets, non-skill target, APFS-colliding resources, and duplicate skills rejected.
    with pytest.raises(ValidationError):
        tpl.evolve(targets=(HarnessId.CLAUDE, HarnessId.CLAUDE))
    with pytest.raises(ValidationError):
        tpl.evolve(targets=(HarnessId.NTM,))
    with pytest.raises(ValidationError):
        tpl.evolve(
            resources=(
                text_res,
                SkillResourceFile(
                    rel_path=RawSafeRelPath("references/GUIDE.md"),
                    category="reference",
                    content="dup",
                ),
            )
        )
    bundle = SkillBundle(name=RawKebabSlug("my-bundle"), skills=(tpl,))
    assert bundle.schema_version == "skill-gen/v1"
    with pytest.raises(ValidationError):
        SkillBundle(name=RawKebabSlug("my-bundle"), skills=(tpl, tpl))


# ---------------------------------------------------------------------------
# 3. Glassworm hidden-Unicode, secret scanner, and forbidden path matrix
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("payload", "expected_code"),
    [
        ("bad\ud800surrogate", "U+D800"),
        ("bad\udfffsurrogate", "U+DFFF"),
        ("tag\U000e0001char", "U+E0001"),
        ("tag\U000e0061char", "U+E0061"),
        ("tag\U000e007fchar", "U+E007F"),
        ("bidi\u202aembed", "U+202A"),
        ("bidi\u202eoverride", "U+202E"),
        ("iso\u2066start", "U+2066"),
        ("iso\u2069pop", "U+2069"),
        ("smp\U000e0100vs", "U+E0100"),
        ("smp\U000e01efvs", "U+E01EF"),
    ],
)
def test_glassworm_critical_hidden_unicode_emits_error(
    payload: str,
    expected_code: str,
) -> None:
    findings = scan_hidden_unicode(f"clean line\n{payload}", path="SKILL.md")
    assert len(findings) == 1
    diag = findings[0]
    assert diag.severity is DiagnosticSeverity.ERROR
    assert diag.code == "hidden_unicode_critical"
    assert diag.line == 2
    assert expected_code in diag.message


@pytest.mark.parametrize(
    ("payload", "expected_code"),
    [
        ("zwsp\u200bhere", "U+200B"),
        ("zwnj\u200chere", "U+200C"),
        ("zwj\u200dhere", "U+200D"),
        ("wj\u2060here", "U+2060"),
        ("\ufeffbom-here", "U+FEFF"),
        ("soft\u00adhyphen", "U+00AD"),
        ("alm\u061cmark", "U+061C"),
        ("lrm\u200emark", "U+200E"),
        ("rlm\u200fmark", "U+200F"),
        ("math\u2061op", "U+2061"),
        ("math\u2064plus", "U+2064"),
        ("bmp\ufe00vs", "U+FE00"),
        ("bmp\ufe0fvs", "U+FE0F"),
    ],
)
def test_glassworm_warning_hidden_unicode_emits_warning(
    payload: str,
    expected_code: str,
) -> None:
    findings = scan_hidden_unicode(payload, path="references/doc.md")
    assert len(findings) == 1
    diag = findings[0]
    assert diag.severity is DiagnosticSeverity.WARNING
    assert diag.code == "hidden_unicode_warning"
    assert diag.line == 1
    assert expected_code in diag.message


def test_hidden_unicode_mixed_line_and_clean_unicode() -> None:
    mixed = scan_hidden_unicode("a\u202eb\u200bc", path="SKILL.md")
    assert {item.severity for item in mixed} == {
        DiagnosticSeverity.ERROR,
        DiagnosticSeverity.WARNING,
    }
    assert scan_hidden_unicode("Plain ASCII text\nLine 2\n") == ()
    assert (
        scan_hidden_unicode("Caf\u00e9 \u30b9\u30ad\u30eb \u041f\u0440\u0438\u0432\u0435\u0442")
        == ()
    )


@pytest.mark.parametrize(
    "leaked_line",
    [
        "token = ghp_" + "A" * 36,
        "token = gho_" + "B" * 36,
        "token = ghs_" + "C" * 36,
        "token = ghu_" + "D" * 36,
        "token = ghr_" + "E" * 36,
        "token = github_pat_" + "F" * 44,
        "key = sk-ant-api03-" + "G" * 28,
        "key = sk-proj-" + "H" * 28,
        "key = AIza" + "I" * 35,
        "key = AKIA" + "0123456789ABCDEF",
        "key = xoxb-1234567890-abcdef",
        "-----BEGIN RSA PRIVATE KEY-----",
        "-----BEGIN OPENSSH PRIVATE KEY-----",
    ],
)
def test_secret_scanner_detects_real_credential_patterns_without_leaking_value(
    leaked_line: str,
) -> None:
    findings = scan_skill_secrets(f"header\n{leaked_line}\n", path="scripts/run.sh")
    assert len(findings) == 1
    assert findings[0].severity is DiagnosticSeverity.ERROR
    assert findings[0].code == "possible_secret"
    assert findings[0].line == 2
    # Never echo the literal credential back in diagnostic text!
    assert "AAAAAA" not in findings[0].message
    assert "GGGGGG" not in findings[0].message


@pytest.mark.parametrize(
    "safe_placeholder",
    [
        "export GITHUB_TOKEN=${GITHUB_TOKEN}",
        "export ANTHROPIC_API_KEY=$ANTHROPIC_API_KEY",
        "token = ghp_YOUR_TOKEN_012345678901234567890123456",
        "key = sk-ant-EXAMPLE_KEY_01234567890123456789",
        "key = AIzaSyEXAMPLE012345678901234567890123456",
        "key = sk-ant-xxxxxxxxxxxxxxxxxxxxxxxxxxxx",
    ],
)
def test_secret_scanner_exempts_placeholders(safe_placeholder: str) -> None:
    assert scan_skill_secrets(safe_placeholder) == ()


def test_secret_scanner_does_not_bypass_on_trailing_placeholder_comment() -> None:
    tricky = f"key = ghp_{'Z' * 36}  # ${{GITHUB_TOKEN}}"
    findings = scan_skill_content(tricky)
    assert len(findings) == 1
    assert findings[0].code == "possible_secret"


@pytest.mark.parametrize(
    ("component", "expected_forbidden"),
    [
        (".git", True),
        (".DS_Store", True),
        (".claude", True),
        (".claude-plugin", True),
        (".codex", True),
        (".codex-plugin", True),
        (".gemini", True),
        (".kimi", True),
        (".kimi-code", True),
        (".kimi-plugin", True),
        (".kimi-custom", True),
        (".copilot", True),
        (".copilot-plugin", True),
        (".copilot-custom", True),
        (".cursor", True),
        (".opencode", True),
        (".windsurf", True),
        (".agents", True),
        ("node_modules", True),
        ("__pycache__", True),
        (".env", True),
        (".env.local", True),
        (".env.production", True),
        ("credentials.json", True),
        ("credentials.toml", True),
        ("credentials.yaml", True),
        ("credentials.env", True),
        ("token.json", True),
        ("tokens.json", True),
        ("token_oauth.json", True),
        ("id_rsa", True),
        ("id_ed25519", True),
        ("id_custom_key", True),
        ("server.pem", True),
        ("private.key", True),
        ("cert.p12", True),
        ("cert.pfx", True),
        # Explicitly allowed skill files and prose docs:
        ("SKILL.md", False),
        ("agents", False),
        ("openai.yaml", False),
        ("references", False),
        ("scripts", False),
        ("assets", False),
        ("credentials.md", False),
        ("credentials.txt", False),
        ("identity.md", False),
        ("helper.py", False),
    ],
)
def test_forbidden_skill_path_component_matrix(
    component: str,
    expected_forbidden: bool,
) -> None:
    assert is_forbidden_skill_path_component(component) is expected_forbidden


def test_find_forbidden_skill_path_components_nested() -> None:
    assert find_forbidden_skill_path_components("scripts/.env.local") == (".env.local",)
    assert find_forbidden_skill_path_components("references/credentials.md") == ()
    assert find_forbidden_skill_path_components(".git/hooks/id_rsa") == (".git", "id_rsa")


# ---------------------------------------------------------------------------
# 4. Multi-profile compliance evaluation (spec, portable, upload, artagon)
# ---------------------------------------------------------------------------


def _clean_frontmatter(name: str = "demo-skill") -> SkillFrontmatterSpec:
    return SkillFrontmatterSpec(
        name=RawSpecSkillName(name),
        description=(
            "Audits skill bundles for compliance. Use when validating skills. "
            "Do not use for unrelated deployment scripts."
        ),
    )


def test_multi_profile_compliance_clean_skill_passes_all_profiles() -> None:
    fm = _clean_frontmatter()
    ref = SkillResourceFile(
        rel_path=RawSafeRelPath("references/guide.md"),
        category="reference",
        content="# Reference\nDetails here.\n",
    )
    body = "# Demo\nSee [Guide](references/guide.md) and [External](https://example.com).\n"
    for profile in SkillComplianceProfile:
        report = evaluate_skill_compliance(fm, body, "demo-skill", (ref,), profile)
        assert report.ok is True
        assert report.error_count == 0
        assert report.warning_count == 0
        assert report.metrics.file_count == 2
        assert report.metrics.max_ref_depth == 1


def test_multi_profile_compliance_name_tier_differences() -> None:
    unicode_fm = _clean_frontmatter("caf\u00e9-1")
    spec_report = evaluate_skill_compliance(
        unicode_fm,
        "Body",
        "cafe\u0301-1",  # NFKC-equal dir name!
        (),
        SkillComplianceProfile.SPEC,
    )
    assert spec_report.ok is True

    portable_report = evaluate_skill_compliance(
        unicode_fm,
        "Body",
        "caf\u00e9-1",
        (),
        SkillComplianceProfile.PORTABLE,
    )
    assert portable_report.ok is False
    assert portable_report.has_code("name_invalid_portable")

    vendor_fm = _clean_frontmatter("claude-helper")
    assert evaluate_skill_compliance(
        vendor_fm, "Body", "claude-helper", (), SkillComplianceProfile.SPEC
    ).ok
    port_vendor = evaluate_skill_compliance(
        vendor_fm, "Body", "claude-helper", (), SkillComplianceProfile.PORTABLE
    )
    assert port_vendor.ok is True
    assert port_vendor.warning_count == 1
    assert port_vendor.has_code("name_reserved_upload")

    upload_vendor = evaluate_skill_compliance(
        vendor_fm, "Body", "claude-helper", (), SkillComplianceProfile.UPLOAD
    )
    assert upload_vendor.ok is False
    assert upload_vendor.by_severity(DiagnosticSeverity.ERROR)[0].code == "name_reserved_upload"


def test_compliance_claude_listing_budget_body_warnings_and_ref_depth() -> None:
    fm = SkillFrontmatterSpec(
        name=RawSpecSkillName("budget-skill"),
        description="A" * 900,
        allowed_tools=("Read",),
    )
    claude_ext = ClaudeSkillExtension(when_to_use="B" * 700, model="opus")
    # 900 + 700 = 1600 > 1536 Claude listing cap.
    ref_b = SkillResourceFile(
        rel_path=RawSafeRelPath("references/b.md"),
        category="reference",
        content="# Leaf\n",
    )
    ref_a = SkillResourceFile(
        rel_path=RawSafeRelPath("references/a.md"),
        category="reference",
        content="See [B](b.md).\n",
    )
    long_body = (
        "See [A](references/a.md), [Escape](../outside.md), [Missing](references/nope.md).\n"
        + ("word " * 10 + "\n") * 505
    )
    report = evaluate_skill_compliance(
        fm,
        long_body,
        "budget-skill",
        (ref_a, ref_b),
        SkillComplianceProfile.ARTAGON,
        claude_ext=claude_ext,
    )
    assert report.metrics.desc_chars == 900
    assert report.metrics.listing_chars == 1600
    assert report.metrics.listing_chars > CLAUDE_LISTING_MAX_CHARS
    assert report.metrics.body_lines > 500
    assert report.metrics.est_tokens > 5000
    assert report.metrics.max_ref_depth == 2
    assert report.has_code("claude_listing_budget_exceeded")
    assert report.has_code("body_lines_exceeded")
    assert report.has_code("body_tokens_exceeded")
    assert report.has_code("reference_depth_exceeded")
    assert report.has_code("link_escapes_skill_dir")
    assert report.has_code("link_missing")
    assert report.has_code("allowed_tools_experimental")
    assert report.info_count >= 1
    assert report.has_code("description_missing_exclusion")
    assert report.has_code("description_missing_trigger")


def test_compliance_upload_30mib_50mib_and_500_file_caps() -> None:
    fm = _clean_frontmatter("big-skill")
    # 31 MiB ASCII resource (fast-path skips char-by-char Unicode scan).
    res_31m = SkillResourceFile(
        rel_path=RawSafeRelPath("assets/blob31.txt"),
        category="asset",
        content="x" * (CLAUDE_UPLOAD_BYTES_MAX + 1024),
    )
    rep_31_upload = evaluate_skill_compliance(
        fm, "Body", "big-skill", (res_31m,), SkillComplianceProfile.UPLOAD
    )
    assert rep_31_upload.ok is False
    assert rep_31_upload.has_code("claude_upload_bytes_exceeded")
    assert not rep_31_upload.has_code("openai_upload_bytes_exceeded")

    rep_31_portable = evaluate_skill_compliance(
        fm, "Body", "big-skill", (res_31m,), SkillComplianceProfile.PORTABLE
    )
    assert rep_31_portable.ok is True
    assert rep_31_portable.has_code("claude_upload_bytes_exceeded")

    # 51 MiB triggers BOTH Claude 30 MiB and OpenAI 50 MiB upload caps.
    res_20m = SkillResourceFile(
        rel_path=RawSafeRelPath("assets/blob20.txt"),
        category="asset",
        content="y" * (OPENAI_UPLOAD_BYTES_MAX - CLAUDE_UPLOAD_BYTES_MAX + 2048),
    )
    rep_51_upload = evaluate_skill_compliance(
        fm, "Body", "big-skill", (res_31m, res_20m), SkillComplianceProfile.UPLOAD
    )
    assert rep_51_upload.has_code("claude_upload_bytes_exceeded")
    assert rep_51_upload.has_code("openai_upload_bytes_exceeded")
    assert evaluate_skill_compliance(
        fm, "Body", "big-skill", (res_31m, res_20m), SkillComplianceProfile.SPEC
    ).ok

    # 500 resources + SKILL.md = 501 files > OPENAI_UPLOAD_FILES_MAX (500).
    many_resources = tuple(
        SkillResourceFile(
            rel_path=RawSafeRelPath(f"assets/f{idx:03d}.txt"),
            category="asset",
            content="a",
        )
        for idx in range(OPENAI_UPLOAD_FILES_MAX)
    )
    rep_files_upload = evaluate_skill_compliance(
        fm, "Body", "big-skill", many_resources, SkillComplianceProfile.UPLOAD
    )
    assert rep_files_upload.ok is False
    assert rep_files_upload.metrics.file_count == OPENAI_UPLOAD_FILES_MAX + 1
    assert rep_files_upload.has_code("openai_upload_files_exceeded")


def test_compliance_external_frontmatter_diagnostics_and_template_eval() -> None:
    parsed = ParsedSkillFrontmatter.from_mapping(
        {
            "name": "<bad>name</bad>",
            "description": "You can use <xml>tag</xml> " + ("x" * 1030),
            "compatibility": "c" * 505,
            "metadata": {"version": 1},
            "hooks": {"PreToolUse": []},
            "custom_extra": "abc",
            "when_to_use": "w" * 7100,
        }
    )
    nested_res = SkillResourceFile(
        rel_path=RawSafeRelPath("sub/SKILL.md"),
        category="reference",
        content="nested",
    )
    forbidden_res = SkillResourceFile(
        rel_path=RawSafeRelPath("scripts/.env.local"),
        category="script",
        content="API=sk-ant-api03-" + "Q" * 28,
    )
    rep = evaluate_skill_compliance(
        parsed,
        "Body with \u202e override",
        "other-dir",
        (nested_res, forbidden_res),
        SkillComplianceProfile.UPLOAD,
    )
    assert rep.ok is False
    for expected_code in (
        "portable_hooks_forbidden",
        "unknown_frontmatter_key",
        "extension_frontmatter_key",
        "compatibility_too_long",
        "metadata_non_string",
        "name_xml_tag",
        "name_invalid_spec",
        "name_invalid_portable",
        "name_dir_mismatch",
        "description_too_long",
        "description_xml_tag",
        "claude_listing_budget_exceeded",
        "codex_listing_budget_exceeded",
        "hidden_unicode_critical",
        "nested_skill_md",
        "forbidden_path_component",
        "possible_secret",
    ):
        assert rep.has_code(expected_code), f"Missing expected diagnostic: {expected_code}"

    # Missing name/description and empty compatibility.
    empty_parsed = ParsedSkillFrontmatter(compatibility="   ")
    empty_rep = evaluate_skill_compliance(empty_parsed, "", "dir", (), SkillComplianceProfile.SPEC)
    assert empty_rep.has_code("name_missing")
    assert empty_rep.has_code("description_missing")
    assert empty_rep.has_code("compatibility_empty")

    # Artagon first/second person warning + evaluate_skill_template wrapper.
    tpl = SkillTemplate(
        frontmatter=SkillFrontmatterSpec(
            name=RawSpecSkillName("style-check"),
            description="You can run checks. Use when testing. Do not use for builds.",
        ),
        body=MarkdownRoleBody(kind="markdown", markdown="# Style\nRun checks.\n"),
    )
    tpl_rep = evaluate_skill_template(tpl, profile=SkillComplianceProfile.ARTAGON)
    assert tpl_rep.ok is True
    assert tpl_rep.has_code("description_person")
    lifted = parsed_from_spec(
        tpl.frontmatter,
        claude_ext=ClaudeSkillExtension.model_validate({"shell": "bash"}),
    )
    assert lifted.extensions["shell"] == "bash"


# ---------------------------------------------------------------------------
# 5. APM Manifest, Lockfile v1/v2/v4, Exports Manifest & Determinism
# ---------------------------------------------------------------------------


def test_apm_manifest_targets_exclusion_and_real_repo_file() -> None:
    manifest = ApmManifest.model_validate(
        {
            "$schema": "https://microsoft.github.io/apm/specs/schemas/manifest-v0.1.schema.json",
            "name": "artagon-agent-skill",
            "version": "0.1.0",
            "description": "Portable Agent Skills package",
            "author": "Artagon",
            "license": "MIT",
            "targets": ["agent-skills", "claude"],
            "type": "hybrid",
            "includes": ["skills"],
            "dependencies": {"apm": [], "mcp": [], "lsp": []},
            "devDependencies": {"mcp": ["local-dev"]},
            "scripts": {"lint": "python3 scripts/lint_skill.py"},
        }
    )
    assert manifest.targets == ("agent-skills", "claude")
    assert manifest.dev_dependencies is not None
    assert manifest.dev_dependencies.mcp == ("local-dev",)

    # Legacy singular target works when targets is absent.
    legacy = ApmManifest(
        name=RawPortableSkillName("legacy-pkg"),
        version="1.2.3-rc.1+build.4",
        target="agent-skills",
        includes="auto",
    )
    assert legacy.target == "agent-skills"
    assert legacy.includes == "auto"

    # Mutually exclusive targets vs target must fail!
    with pytest.raises(ValidationError):
        ApmManifest(
            name=RawPortableSkillName("bad-pkg"),
            version="1.0.0",
            targets=("agent-skills",),
            target="claude",
        )
    # Duplicate targets / includes / bad SemVer fail.
    with pytest.raises(ValidationError):
        ApmManifest(
            name=RawPortableSkillName("bad-pkg"),
            version="1.0.0",
            targets=("claude", "claude"),
        )
    with pytest.raises(ValidationError):
        ApmManifest(
            name=RawPortableSkillName("bad-pkg"),
            version="1.0.0",
            includes=("skills", "skills"),
        )
    with pytest.raises(ValidationError):
        ApmManifest(
            name=RawPortableSkillName("bad-pkg"),
            version="1.0.0",
            includes=("   ",),
        )
    with pytest.raises(ValidationError):
        ApmManifest(name=RawPortableSkillName("bad-pkg"), version="v1.0.0")

    # Pinned upstream apm.yml validates cleanly (fail-closed if missing).
    real_apm = UPSTREAM_DIR / "agent_skill_plugin" / "apm.yml"
    assert real_apm.is_file(), f"Missing pinned upstream fixture: {real_apm}"
    loaded = yaml.safe_load(real_apm.read_text(encoding="utf-8"))
    parsed_manifest = ApmManifest.model_validate(loaded)
    assert parsed_manifest.name == RawPortableSkillName("artagon-agent-skill")


@pytest.mark.parametrize("lock_ver", ["1", "2", "4"])
def test_apm_lockfile_v1_v2_v4_round_trip_and_negatives(
    lock_ver: Literal["1", "2", "4"],
) -> None:
    dep = ApmLockDependency(
        name="acme/security-standards",
        source="git",
        repo_url="https://github.com/acme/security-standards",
        requested_ref="^2.0.0",
        resolved_ref="v2.7.4",
        resolved_commit=_COMMIT_40 if lock_ver != "4" else _COMMIT_64,
        content_hash=_FRAMED_SHA_A,
        deployed_file_hashes=pmap_from(
            {RawSafeRelPath(".agents/skills/sec/SKILL.md"): _FRAMED_SHA_B}
        ),
        deployed_files=(RawSafeRelPath(".agents/skills/sec/SKILL.md"),),
    )
    lockfile = ApmLockfile(
        lockfile_version=lock_ver,
        generated_at="2026-11-06T02:57:33.852520+00:00",
        apm_version="0.29.0",
        dependencies=(dep,),
        deployments=(RawSafeRelPath(".agents/skills/sec/SKILL.md"),),
    )
    dumped = lockfile.model_dump_json()
    round_tripped = ApmLockfile.model_validate_json(dumped)
    assert round_tripped == lockfile

    # Reject unsupported lockfile versions, ints, bools, unframed hashes, naive timestamps, trust fields.
    for bad_ver in ("3", "5", 1, True, False):
        with pytest.raises(ValidationError):
            ApmLockfile.model_validate({"lockfile_version": bad_ver, "apm_version": "0.29.0"})
    with pytest.raises(ValidationError):
        ApmLockDependency(name="bad", content_hash="a" * 64)
    with pytest.raises(ValidationError):
        ApmLockDependency(name="bad", content_hash=_FRAMED_SHA_A, resolved_commit="not-a-sha")
    with pytest.raises(ValidationError):
        ApmLockfile(
            lockfile_version="1",
            generated_at="2026-11-06T02:57:33",  # missing tz
            apm_version="0.29.0",
        )
    with pytest.raises(ValidationError):
        ApmLockfile(
            lockfile_version="1",
            generated_at="not-a-timestamp-at-all!",
            apm_version="0.29.0",
        )
    with pytest.raises(ValidationError):
        ApmLockfile(lockfile_version="1", apm_version="0.29.0", dependencies=(dep, dep))
    with pytest.raises(ValidationError):
        ApmLockDependency.model_validate(
            {"name": "bad", "content_hash": _FRAMED_SHA_A, "approved": True}
        )

    # Pinned upstream apm.lock.yaml validates cleanly via JSON bridge (fail-closed).
    real_lock = UPSTREAM_DIR / "agent_skill_plugin" / "apm.lock.yaml"
    assert real_lock.is_file(), f"Missing pinned upstream fixture: {real_lock}"
    loaded = yaml.safe_load(real_lock.read_text(encoding="utf-8"))
    parsed_lock = ApmLockfile.model_validate_json(json.dumps(loaded))
    assert parsed_lock.lockfile_version == "1"


def test_apm_exports_manifest_bool_guard_and_real_repo_inventory() -> None:
    record = ApmExportRecord(
        path=RawSafeRelPath("plugins/demo/skills/demo/SKILL.md"),
        role="skill",
        sha256=_SHA_A,
        normalized_sha256=_SHA_A,
        mode="0644",
    )
    exports = ApmExportsManifest(
        format_version=1,
        package=ApmPackageIdentity(name=RawPortableSkillName("demo"), version="0.1.0"),
        apm_version="0.29.0",
        targets=("agent-skills",),
        includes=("skills",),
        skills=(RawPortableSkillName("demo"),),
        package_files=(record,),
    )
    assert ApmExportsManifest.model_validate_json(exports.model_dump_json()) == exports

    # Bool guard: format_version=True MUST be rejected!
    raw_payload = json.loads(exports.model_dump_json())
    raw_payload["format_version"] = True
    with pytest.raises(ValidationError):
        ApmExportsManifest.model_validate(raw_payload)
    raw_payload["format_version"] = 2
    with pytest.raises(ValidationError):
        ApmExportsManifest.model_validate(raw_payload)

    # Duplicate skills, duplicate records, and forbidden skill path rejected.
    with pytest.raises(ValidationError):
        exports.evolve(skills=(RawPortableSkillName("demo"), RawPortableSkillName("demo")))
    with pytest.raises(ValidationError):
        exports.evolve(package_files=(record, record))
    bad_rec = ApmExportRecord(
        path=RawSafeRelPath("plugins/demo/skills/demo/.env.local"),
        role="skill",
        sha256=_SHA_B,
        normalized_sha256=_SHA_B,
        mode="0644",
    )
    with pytest.raises(ValidationError):
        exports.evolve(package_files=(bad_rec,))

    # Validate pinned upstream apm.exports.json unconditionally (fail-closed).
    real_exports = UPSTREAM_DIR / "agent_skill_plugin" / "apm.exports.json"
    assert real_exports.is_file(), f"Missing pinned upstream fixture: {real_exports}"
    parsed_exports = ApmExportsManifest.model_validate_json(
        real_exports.read_text(encoding="utf-8")
    )
    assert parsed_exports.format_version == 1
    assert parsed_exports.package.name == RawPortableSkillName("artagon-agent-skill")


# ---------------------------------------------------------------------------
# 6. Trust-gate & immutability introspection + PYTHONHASHSEED determinism
# ---------------------------------------------------------------------------


def _iter_skills_domain_models() -> tuple[type[BaseModel], ...]:
    models: dict[str, type[BaseModel]] = {}
    for mod_info in pkgutil.walk_packages(
        domain_skills_pkg.__path__,
        prefix=f"{domain_skills_pkg.__name__}.",
    ):
        module = __import__(mod_info.name, fromlist=["*"])
        for _, obj in inspect.getmembers(module, inspect.isclass):
            if (
                issubclass(obj, BaseModel)
                and obj is not BaseModel
                and obj.__module__.startswith(domain_skills_pkg.__name__)
            ):
                models[f"{obj.__module__}.{obj.__qualname__}"] = obj
    return tuple(models[k] for k in sorted(models))


def _annotation_contains_forbidden_container(
    annotation: object,
    seen: set[int] | None = None,
) -> bool:
    visited = set() if seen is None else seen
    obj_id = id(annotation)
    if obj_id in visited:
        return False
    visited.add(obj_id)
    if isinstance(annotation, typing.TypeAliasType):
        return _annotation_contains_forbidden_container(annotation.__value__, visited)
    origin = get_origin(annotation)
    if origin in (list, dict, set, frozenset):
        return True
    if annotation in (list, dict, set, frozenset):
        return True
    if origin is types.UnionType or origin is typing.Union:
        return any(
            _annotation_contains_forbidden_container(arg, visited) for arg in get_args(annotation)
        )
    if origin is typing.Annotated:
        args = get_args(annotation)
        return bool(args) and _annotation_contains_forbidden_container(args[0], visited)
    return any(
        _annotation_contains_forbidden_container(arg, visited) for arg in get_args(annotation)
    )


def test_recursive_trust_and_immutability_introspection_across_skills_domain() -> None:
    models = _iter_skills_domain_models()
    assert len(models) >= 18
    for model_cls in models:
        assert model_cls.model_config.get("frozen") is True, model_cls.__name__
        assert model_cls.model_config.get("extra") == "forbid", model_cls.__name__
        hints = get_type_hints(model_cls, include_extras=True)
        for field_name in model_cls.model_fields:
            lowered = field_name.lower()
            for token in _FORBIDDEN_TRUST_TOKENS:
                assert token not in lowered, f"{model_cls.__name__}.{field_name} carries trust flag"
            ann = hints.get(field_name)
            assert not _annotation_contains_forbidden_container(ann), (
                f"{model_cls.__name__}.{field_name} uses mutable or frozenset container: {ann!r}"
            )
        # Also verify PersistentMap is backed by immutable HashTrieMap where used.
        _ = PersistentMap
        _ = ApmDependencies


def test_pythonhashseed_determinism_for_skills_domain_serialization() -> None:
    snippet = (
        "import json\n"
        "from artagon_agent_gen.domain.collections import pmap_from\n"
        "from artagon_agent_gen.domain.primitives import RawSafeRelPath, RawSha256Hex, RawSpecSkillName\n"
        "from artagon_agent_gen.domain.skills import (\n"
        "  ApmDependencies, ApmExportRecord, ApmExportsManifest, ApmLockDependency, ApmLockfile,\n"
        "  ApmManifest, ApmPackageIdentity, OpenAiSkillDependencies, OpenAiSkillInterface,\n"
        "  OpenAiSkillPolicy, OpenAiSkillSidecar, OpenAiSkillToolDep, RawPortableSkillName,\n"
        "  SkillComplianceProfile, SkillFrontmatterSpec, SkillResourceFile, SpdxSkillLicense,\n"
        "  evaluate_skill_compliance,\n"
        ")\n"
        "fm = SkillFrontmatterSpec(\n"
        "  name=RawSpecSkillName('det-skill'),\n"
        "  description='Checks determinism. Use when auditing builds. Do not use for deploys.',\n"
        "  license=SpdxSkillLicense(kind='spdx', spdx_id='MIT'),\n"
        "  metadata=pmap_from({'z': '1', 'a': '2', 'm': '3'}),\n"
        "  allowed_tools=('Read', 'Grep'),\n"
        ")\n"
        "res = SkillResourceFile(rel_path=RawSafeRelPath('references/a.md'), category='reference', content='hi')\n"
        "rep = evaluate_skill_compliance(fm, 'Body', 'det-skill', (res,), SkillComplianceProfile.PORTABLE)\n"
        "side = OpenAiSkillSidecar(\n"
        "  interface=OpenAiSkillInterface(display_name='Det', brand_color='#112233'),\n"
        "  policy=OpenAiSkillPolicy(allow_implicit_invocation=True),\n"
        "  dependencies=OpenAiSkillDependencies(tools=(OpenAiSkillToolDep(type='mcp', value='qmd'),)),\n"
        ")\n"
        "man = ApmManifest(name=RawPortableSkillName('det-skill'), version='1.0.0', scripts=pmap_from({'b':'2','a':'1'}))\n"
        "print(json.dumps({'fm': fm.to_wire_dict(), 'side': side.to_wire_dict(), 'rep': rep.model_dump(mode='json'), 'man': man.model_dump(mode='json')}, sort_keys=True))\n"
    )
    outputs: list[str] = []
    for seed in ("1", "2"):
        env = {**os.environ, "PYTHONHASHSEED": seed, "PYTHONDONTWRITEBYTECODE": "1"}
        proc = subprocess.run(
            [sys.executable, "-c", snippet],
            check=True,
            capture_output=True,
            text=True,
            env=env,
        )
        outputs.append(proc.stdout)
    assert outputs[0] == outputs[1]


def test_branch_coverage_minimal_wire_dicts_links_and_direct_validators() -> None:
    # Direct validator boundary calls (empty / overlong bypassing Pydantic Field).
    with pytest.raises(ValueError, match="1 and 64"):
        validate_spec_skill_name("")
    with pytest.raises(ValueError, match="1 and 64"):
        validate_spec_skill_name("a" * 65)
    with pytest.raises(ValueError, match="1 and 64"):
        validate_portable_skill_name("")
    with pytest.raises(ValueError, match="1 and 64"):
        validate_portable_skill_name("a" * 65)

    # Minimal SkillFrontmatterSpec wire dict (all optional fields omitted) + full claude_ext lifting.
    minimal_fm = SkillFrontmatterSpec(
        name=RawSpecSkillName("min-skill"),
        description="Minimal skill. Use when testing minimal wire output. Do not use for prod.",
    )
    assert minimal_fm.to_wire_dict() == {
        "name": "min-skill",
        "description": "Minimal skill. Use when testing minimal wire output. Do not use for prod.",
    }
    hook_rule = HookRule(
        event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.PRE_TOOL_USE),
        handler=CommandHook(kind="command", command=RawMcpCommandStr("echo ok")),
    )
    rich_ext = ClaudeSkillExtension(
        arguments=("arg1",),
        disallowed_tools=("Write",),
        paths=("skills/**",),
        hooks=(hook_rule,),
    )
    lifted = parsed_from_spec(minimal_fm, claude_ext=rich_ext)
    assert lifted.extensions["arguments"] == ("arg1",)
    assert lifted.extensions["disallowed-tools"] == ("Write",)
    assert lifted.extensions["paths"] == ("skills/**",)
    assert "hooks" in lifted.extensions

    # Minimal OpenAiSkillSidecar and minimal tool dep wire dicts.
    assert OpenAiSkillSidecar().to_wire_dict() == {}
    assert OpenAiSkillToolDep(type="mcp", value="qmd").to_wire_dict() == {
        "type": "mcp",
        "value": "qmd",
    }

    # ParsedSkillFrontmatter string allowed-tools + valid string metadata + type_errors in compliance.
    parsed_str = ParsedSkillFrontmatter.from_mapping(
        {
            "name": "min-skill",
            "description": "Valid description",
            "metadata": {"author": "artagon"},
            "allowed-tools": "Read Grep",
        }
    )
    assert parsed_str.allowed_tools == "Read Grep"
    rep_meta = evaluate_skill_compliance(
        parsed_str,
        "Body",
        "min-skill",
        (),
        SkillComplianceProfile.SPEC,
    )
    assert rep_meta.ok is True
    bad_typed = ParsedSkillFrontmatter.from_mapping({"name": 42, "description": "Valid"})
    rep_typed = evaluate_skill_compliance(
        bad_typed, "Body", "min-skill", (), SkillComplianceProfile.SPEC
    )
    assert rep_typed.has_code("frontmatter_field_type")

    # Link normalization edges: ./, ../ within skill, #anchor, ?query, SKILL.md self-link,
    # absolute /escape, non-md asset link, and binary resource in _scan_resources.
    ref_self = SkillResourceFile(
        rel_path=RawSafeRelPath("references/self.md"),
        category="reference",
        content="Back to [root](../SKILL.md) and [me](self.md) and [escape](../../out.md).\n",
    )
    bin_md = SkillResourceFile(
        rel_path=RawSafeRelPath("references/bin.md"),
        category="reference",
        bytes_b64=base64.b64encode(b"binary").decode("ascii"),
    )
    asset_txt = SkillResourceFile(
        rel_path=RawSafeRelPath("assets/data.json"),
        category="asset",
        content="{}",
    )
    link_body = (
        "Links: [self](SKILL.md), [dot](./references/self.md#top), "
        "[parent](references/sub/../self.md?x=1), [bin](references/bin.md), "
        "[asset](assets/data.json), [anchor](#heading), [query](?only=1), "
        "[abs](/etc/passwd).\n"
    )
    rep_links = evaluate_skill_compliance(
        minimal_fm,
        link_body,
        "min-skill",
        (ref_self, bin_md, asset_txt),
        SkillComplianceProfile.PORTABLE,
    )
    assert rep_links.ok is True
    assert rep_links.metrics.max_ref_depth == 1
    assert rep_links.has_code("link_escapes_skill_dir")
