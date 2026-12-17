"""Pure domain unit, schema, policy, and Hypothesis property tests for rule-gen/v2 workspace rules."""

from __future__ import annotations

import jsonschema
import pytest
from hypothesis import given, strategies as st
from pydantic import TypeAdapter, ValidationError

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.primitives import RawSafeRelPath
from artagon_agent_gen.domain.templates.codex_execpolicy import (
    CodexExecPolicyBundle,
    CodexPrefixRule,
)
from artagon_agent_gen.domain.templates.workspace_rules import (
    OUT_OF_BOUNDS_DOC_NAMES,
    WORKSPACE_RULE_TARGET_DIRS,
    AgyAlwaysOn,
    AgyGlob,
    AgyManual,
    AgyModelDecision,
    ClaudeAlways,
    ClaudePaths,
    FileBody,
    RequiredCodexVector,
    WorkspaceRule,
    WorkspaceRuleBundle,
    WorkspaceRulePolicy,
    compile_workspace_rule_bundle_in_memory,
    render_antigravity_workspace_rule,
    render_claude_workspace_rule,
    validate_workspace_rule_bundle,
)
from artagon_agent_gen.shims.paths import check_no_machine_local_paths


def _sample_codex_bundle(slug: str = "py_rule_uv") -> CodexExecPolicyBundle:
    return CodexExecPolicyBundle(
        slug=slug,
        header="Generic uv policy",
        rules=(
            CodexPrefixRule(
                pattern=(("pip", "pip3"), "install"),
                decision="forbidden",
                justification="Use uv instead of bare pip.",
                match=(("pip", "install", "ruff"),),
                not_match=(("uv", "sync"),),
            ),
        ),
    )


def _sample_bundle(
    *,
    project_tokens: tuple[str, ...] = ("artagon-skills-eval", "artagon_eval_*", "HarnessProfile"),
) -> WorkspaceRuleBundle:
    return WorkspaceRuleBundle(
        schema_version="rule-gen/v2",
        project_tokens=project_tokens,
        rules=(
            WorkspaceRule(
                slug="py_rule_types",
                scope="generic",
                description="Generic Python typing rule.",
                body=FileBody(kind="file", path=RawSafeRelPath("bodies/py_rule_types.md")),
                claude=ClaudePaths(kind="paths", paths=("**/*.py",)),
                antigravity=AgyGlob(kind="glob", globs=("**/*.py", "*.py")),
            ),
            WorkspaceRule(
                slug="ase_rule_security",
                scope="project",
                description="Project security rule.",
                body=FileBody(kind="file", path=RawSafeRelPath("bodies/ase_rule_security.md")),
                claude=ClaudeAlways(kind="always"),
                antigravity=AgyAlwaysOn(kind="always_on"),
            ),
            WorkspaceRule(
                slug="ase_rule_docs",
                scope="project",
                description="Project docs rule.",
                body=FileBody(kind="file", path=RawSafeRelPath("bodies/ase_rule_docs.md")),
                claude=ClaudePaths(kind="paths", paths=("docs/**/*.md",)),
                antigravity=AgyModelDecision(kind="model_decision"),
            ),
        ),
        exec_policies=(_sample_codex_bundle(),),
    )


def _sample_policy() -> WorkspaceRulePolicy:
    return WorkspaceRulePolicy(
        generic_prefixes=("py_rule_", "sh_rule_"),
        project_prefixes=("ase_rule_",),
        codex_prefixes=("py_rule_", "ase_rule_"),
        required_project_tokens=("artagon-skills-eval", "artagon_eval_*", "HarnessProfile"),
        require_paired_claude_and_antigravity=True,
        required_rule_slugs=("py_rule_types", "ase_rule_security", "ase_rule_docs"),
        required_codex_policy_slugs=("py_rule_uv",),
        require_non_empty_exec_policies=True,
        min_codex_forbidden_rules=1,
        min_codex_prompt_rules=0,
    )


def _sample_bodies() -> dict[str, str]:
    return {
        "bodies/py_rule_types.md": "# Python Types\n\nUse strict typing.\n",
        "bodies/ase_rule_security.md": (
            "# Security\n\nNever commit local `file://` URIs in `artagon-skills-eval`.\n"
        ),
        "bodies/ase_rule_docs.md": "# Docs\n\nNever embed `file://` URIs.\n",
    }


def test_workspace_rule_models_draft_2020_12_schemas() -> None:
    for cls in (WorkspaceRuleBundle, WorkspaceRulePolicy, WorkspaceRule, FileBody):
        adapter: TypeAdapter[object] = TypeAdapter(cls)
        jsonschema.Draft202012Validator.check_schema(adapter.json_schema(mode="validation"))
        jsonschema.Draft202012Validator.check_schema(adapter.json_schema(mode="serialization"))


def test_file_body_restricts_paths_strictly_to_bodies_markdown() -> None:
    good = FileBody.model_validate({"kind": "file", "path": "bodies/py_rule_types.md"})
    assert str(good.path) == "bodies/py_rule_types.md"
    for bad in (
        "AGENTS.md",
        "bodies/sub/rule.md",
        "bodies/.hidden.md",
        "bodies/.md",
        "bodies/rule.txt",
        "../bodies/rule.md",
        "/etc/passwd",
    ):
        with pytest.raises(ValidationError):
            _ = FileBody.model_validate({"kind": "file", "path": bad})


def test_workspace_rule_rejects_untagged_activations_and_no_targets() -> None:
    with pytest.raises(ValidationError):
        _ = WorkspaceRule.model_validate(
            {
                "slug": "py_rule_none",
                "scope": "generic",
                "description": "Missing targets.",
                "body": {"kind": "file", "path": "bodies/a.md"},
            }
        )
    with pytest.raises(ValidationError):
        _ = WorkspaceRule.model_validate(
            {
                "slug": "py_rule_untagged",
                "scope": "generic",
                "description": "Untagged activation.",
                "body": {"kind": "file", "path": "bodies/a.md"},
                "claude": {"paths": ["**/*.py"]},
            }
        )
    with pytest.raises(ValidationError):
        _ = WorkspaceRuleBundle.model_validate(
            {
                "schema_version": "rule-gen/v1",
                "rules": [],
            }
        )


def test_compile_in_memory_renders_all_targets_and_allows_bare_prose_file_scheme() -> None:
    bundle = _sample_bundle()
    policy = _sample_policy()
    outputs = compile_workspace_rule_bundle_in_memory(bundle, _sample_bodies(), policy=policy)
    rel_paths = [str(item.rel_path) for item in outputs]
    assert rel_paths == sorted(
        [
            ".claude/rules/py_rule_types.md",
            ".agents/rules/py_rule_types.md",
            ".claude/rules/ase_rule_security.md",
            ".agents/rules/ase_rule_security.md",
            ".claude/rules/ase_rule_docs.md",
            ".agents/rules/ase_rule_docs.md",
            ".codex/rules/py_rule_uv.rules",
        ]
    )
    assert all(item.target_dir in WORKSPACE_RULE_TARGET_DIRS for item in outputs)
    by_path = {str(item.rel_path): item for item in outputs}
    assert by_path[".claude/rules/ase_rule_security.md"].content.startswith("# Security\n")
    assert by_path[".agents/rules/ase_rule_security.md"].content.startswith(
        "---\ntrigger: always_on\ndescription: "
    )
    assert 'globs: "**/*.py, *.py"\n' in by_path[".agents/rules/py_rule_types.md"].content
    assert '  - "**/*.py"\n' in by_path[".claude/rules/py_rule_types.md"].content
    # Global check_no_machine_local_paths remains strict and unchanged.
    with pytest.raises(ValueError, match="Machine-local"):
        check_no_machine_local_paths("bare `file://` token")


def test_policy_rejects_self_weakening_bundle_and_generic_token_leaks() -> None:
    policy = _sample_policy()
    weakened = _sample_bundle(project_tokens=("artagon-skills-eval",))
    with pytest.raises(DomainError) as exc_info:
        validate_workspace_rule_bundle(weakened, policy)
    assert exc_info.value.exit_code is ExitCode.POLICY
    assert exc_info.value.reason_code is ReasonCode.POLICY_VIOLATION

    leaked_bodies = {
        **_sample_bodies(),
        "bodies/py_rule_types.md": "# Python Types\n\nDo not mention artagon_eval_core here.\n",
    }
    with pytest.raises(DomainError) as leak_exc:
        _ = compile_workspace_rule_bundle_in_memory(_sample_bundle(), leaked_bodies, policy=policy)
    assert leak_exc.value.exit_code is ExitCode.POLICY
    assert leak_exc.value.reason_code is ReasonCode.POLICY_VIOLATION


def test_rendered_outputs_reject_concrete_machine_local_paths_and_oversized_rules() -> None:
    bundle = _sample_bundle()
    policy = _sample_policy()
    for bad_snippet in (
        "/Users/alice/repo",
        "/home/bob/repo",
        "/opt/homebrew/bin/tool",
        "file:///etc/passwd",
        "file://localhost/tmp/secret",
    ):
        bad_bodies = {
            **_sample_bodies(),
            "bodies/ase_rule_security.md": f"# Security\n\nPath {bad_snippet}\n",
        }
        with pytest.raises(DomainError) as exc_info:
            _ = compile_workspace_rule_bundle_in_memory(bundle, bad_bodies, policy=policy)
        assert exc_info.value.exit_code is ExitCode.POLICY
        assert exc_info.value.reason_code is ReasonCode.HOME_PATH_LEAK

    oversized_bodies = {
        **_sample_bodies(),
        "bodies/ase_rule_docs.md": "# Docs\n\n" + ("a" * 24_100) + "\n",
    }
    with pytest.raises(DomainError) as size_exc:
        _ = compile_workspace_rule_bundle_in_memory(bundle, oversized_bodies, policy=policy)
    assert size_exc.value.exit_code is ExitCode.POLICY


def test_single_cli_activation_allowed_without_policy_and_manual_trigger_renders() -> None:
    rule = WorkspaceRule(
        slug="custom_manual_rule",
        scope="generic",
        description="Manual rule.",
        body=FileBody(kind="file", path=RawSafeRelPath("bodies/manual.md")),
        antigravity=AgyManual(kind="manual"),
    )
    bundle = WorkspaceRuleBundle(schema_version="rule-gen/v2", rules=(rule,))
    outputs = compile_workspace_rule_bundle_in_memory(
        bundle, {"bodies/manual.md": "# Manual\n\nBody.\n"}
    )
    assert [str(item.rel_path) for item in outputs] == [".agents/rules/custom_manual_rule.md"]
    assert "trigger: manual\n" in outputs[0].content
    with pytest.raises(DomainError) as exc_info:
        _ = render_claude_workspace_rule(rule, "# Manual\n")
    assert exc_info.value.exit_code is ExitCode.POLICY
    claude_only = WorkspaceRule(
        slug="claude_only",
        scope="generic",
        description="Claude only.",
        body=FileBody(kind="file", path=RawSafeRelPath("bodies/c.md")),
        claude=ClaudeAlways(kind="always"),
    )
    with pytest.raises(DomainError) as exc_info2:
        _ = render_antigravity_workspace_rule(claude_only, "# Claude\n")
    assert exc_info2.value.exit_code is ExitCode.POLICY


def test_policy_rejects_overlapping_prefixes_wrong_scope_and_codex_shortfalls() -> None:
    with pytest.raises(ValidationError):
        _ = WorkspaceRulePolicy(generic_prefixes=("py_rule_",), project_prefixes=("py_rule_sub_",))

    bad_scope_bundle = WorkspaceRuleBundle(
        schema_version="rule-gen/v2",
        project_tokens=("artagon-skills-eval", "artagon_eval_*", "HarnessProfile"),
        rules=(
            WorkspaceRule(
                slug="py_rule_types",
                scope="project",
                description="Wrong scope.",
                body=FileBody(kind="file", path=RawSafeRelPath("bodies/py_rule_types.md")),
                claude=ClaudeAlways(kind="always"),
                antigravity=AgyAlwaysOn(kind="always_on"),
            ),
        ),
        exec_policies=(_sample_codex_bundle(),),
    )
    with pytest.raises(DomainError) as scope_exc:
        validate_workspace_rule_bundle(
            bad_scope_bundle,
            WorkspaceRulePolicy(generic_prefixes=("py_rule_",), project_prefixes=("ase_rule_",)),
        )
    assert scope_exc.value.exit_code is ExitCode.POLICY

    strict_codex_policy = WorkspaceRulePolicy(
        require_non_empty_exec_policies=True,
        min_codex_forbidden_rules=2,
        min_codex_prompt_rules=1,
    )
    with pytest.raises(DomainError) as codex_exc:
        validate_workspace_rule_bundle(_sample_bundle(), strict_codex_policy)
    assert codex_exc.value.exit_code is ExitCode.POLICY


@pytest.mark.property
@given(
    slug=st.from_regex(r"py_rule_[a-z][a-z0-9]{0,5}(?:_[a-z0-9]{1,5}){0,2}", fullmatch=True),
    line=st.from_regex(r"[A-Za-z0-9 .,_-]{1,64}", fullmatch=True),
    glob_item=st.from_regex(r"[a-z]{1,6}/\*\.py", fullmatch=True),
)
def test_property_compiled_outputs_stay_within_allowlist_and_deterministic(
    slug: str,
    line: str,
    glob_item: str,
) -> None:
    rule = WorkspaceRule(
        slug=slug,
        scope="generic",
        description=f"Rule {slug}",
        body=FileBody(kind="file", path=RawSafeRelPath(f"bodies/{slug}.md")),
        claude=ClaudePaths(kind="paths", paths=(glob_item,)),
        antigravity=AgyGlob(kind="glob", globs=(glob_item,)),
    )
    bundle = WorkspaceRuleBundle(
        schema_version="rule-gen/v2",
        project_tokens=("ForbiddenProjectToken",),
        rules=(rule,),
    )
    bodies = {f"bodies/{slug}.md": f"# Heading\n\n{line}\n"}
    first = compile_workspace_rule_bundle_in_memory(bundle, bodies)
    second = compile_workspace_rule_bundle_in_memory(bundle, bodies)
    assert first == second
    assert len(first) == 2
    assert all(item.target_dir in WORKSPACE_RULE_TARGET_DIRS for item in first)
    assert all(not str(item.rel_path).endswith("AGENTS.md") for item in first)


def test_r1_council_domain_hardening_frontmatter_autolinks_codex_vectors_and_always_on() -> None:
    """Cover R1 findings A-2/F-2, A-3, F-3/A-4, and F-4 in pure domain validation."""
    assert "GEMINI.md" in OUT_OF_BOUNDS_DOC_NAMES

    # A-3: Leading YAML frontmatter (even after blank lines) is rejected for ClaudeAlways.
    always_rule = WorkspaceRule(
        slug="ase_rule_sec",
        scope="project",
        description="Always-on security rule.",
        body=FileBody(kind="file", path=RawSafeRelPath("bodies/ase_rule_sec.md")),
        claude=ClaudeAlways(kind="always"),
        antigravity=AgyAlwaysOn(kind="always_on"),
    )
    always_bundle = WorkspaceRuleBundle(
        schema_version="rule-gen/v2",
        rules=(always_rule,),
        exec_policies=(_sample_codex_bundle(),),
    )
    for bad_body in (
        '---\npaths:\n  - "never/matches.zzz"\n---\n\n# Security\n',
        "\n\n---\npaths: ['foo']\n---\n# Security\n",
        "   \n---\npaths: ['foo']\n---\n# Security\n",
        "\t\n---\npaths: ['foo']\n---\n# Security\n",
        "\ufeff---\npaths: ['foo']\n---\n# Security\n",
        "---\n# Malformed header\n",
    ):
        with pytest.raises(DomainError) as fm_exc:
            _ = compile_workspace_rule_bundle_in_memory(
                always_bundle, {"bodies/ase_rule_sec.md": bad_body}
            )
        assert fm_exc.value.exit_code is ExitCode.POLICY

    # F-3 / A-4: Autolinks, uppercase FILE://, single-slash file:/, and punctuation blocked.
    for leaked in (
        "See <file:///Users/alice/private/notes.md>.",
        "Use path:/Users/alice/x now.",
        "Open FILE:///Users/alice/x now.",
        "Link [/Users/alice/x] or **/Users/alice/x**.",
        "Emphasis __/home/example/x__ and _/Users/alice/x_ fail.",
        "Double slash //Users/alice/x fails.",
        "Single slash file:/Users/alice/x fails.",
        "Autolink </home/bob/secret> fails.",
    ):
        with pytest.raises(DomainError) as leak_exc:
            _ = compile_workspace_rule_bundle_in_memory(
                always_bundle, {"bodies/ase_rule_sec.md": f"# Security\n\n{leaked}\n"}
            )
        assert leak_exc.value.exit_code is ExitCode.POLICY
        assert leak_exc.value.reason_code is ReasonCode.HOME_PATH_LEAK

    # Bare prose `file://` and remote URL with `/home/` stay valid.
    ok_out = compile_workspace_rule_bundle_in_memory(
        always_bundle,
        {
            "bodies/ase_rule_sec.md": (
                "# Security\n\nNever commit `file://` URIs; see https://example.com/home/docs.\n"
            )
        },
    )
    assert len(ok_out) == 3

    # A-2 / F-2: Duplicate patterns, allow rules, and missing required_codex_vectors fail closed.
    dup_rule = _sample_codex_bundle().rules[0]
    with pytest.raises(ValidationError):
        _ = CodexExecPolicyBundle(slug="dup_bundle", header="Header", rules=(dup_rule, dup_rule))

    cross_dup_bundle = WorkspaceRuleBundle(
        schema_version="rule-gen/v2",
        rules=(always_rule,),
        exec_policies=(
            _sample_codex_bundle(),
            CodexExecPolicyBundle(slug="ase_rule_exec_other", header="Other", rules=(dup_rule,)),
        ),
    )
    with pytest.raises(DomainError) as cross_exc:
        validate_workspace_rule_bundle(cross_dup_bundle, WorkspaceRulePolicy())
    assert cross_exc.value.exit_code is ExitCode.POLICY

    allow_codex = CodexExecPolicyBundle(
        slug="ase_rule_exec_allow",
        header="Allow",
        rules=(
            CodexPrefixRule(
                pattern=("git", "status"),
                decision="allow",
                justification="Allow status.",
                match=(("git", "status"),),
                not_match=(("git", "diff"),),
            ),
        ),
    )
    allow_bundle = WorkspaceRuleBundle(
        schema_version="rule-gen/v2", rules=(always_rule,), exec_policies=(allow_codex,)
    )
    with pytest.raises(DomainError) as allow_exc:
        validate_workspace_rule_bundle(allow_bundle, WorkspaceRulePolicy())
    assert allow_exc.value.exit_code is ExitCode.POLICY

    pinned_policy = WorkspaceRulePolicy(
        required_always_on_slugs=("ase_rule_sec",),
        required_codex_vectors=(
            RequiredCodexVector(argv=("git", "reset", "--hard"), min_decision="forbidden"),
        ),
    )
    with pytest.raises(DomainError) as vec_exc:
        validate_workspace_rule_bundle(always_bundle, pinned_policy)
    assert vec_exc.value.exit_code is ExitCode.POLICY

    # F-4: Switching a required always-on rule to paths/manual fails closed.
    weakened_rule = WorkspaceRule(
        slug="ase_rule_sec",
        scope="project",
        description="Weakened security rule.",
        body=FileBody(kind="file", path=RawSafeRelPath("bodies/ase_rule_sec.md")),
        claude=ClaudePaths(kind="paths", paths=("never/matches.zzz",)),
        antigravity=AgyManual(kind="manual"),
    )
    weakened_bundle = WorkspaceRuleBundle(
        schema_version="rule-gen/v2",
        rules=(weakened_rule,),
        exec_policies=(_sample_codex_bundle(),),
    )
    with pytest.raises(DomainError) as always_exc:
        validate_workspace_rule_bundle(
            weakened_bundle, WorkspaceRulePolicy(required_always_on_slugs=("ase_rule_sec",))
        )
    assert always_exc.value.exit_code is ExitCode.POLICY
