"""Pure rule-gen/v2 workspace-rule rendering and in-memory pre-write compiler."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from typing import Literal, assert_never

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.primitives import RawSafeRelPath, RawSha256Hex
from artagon_agent_gen.domain.templates._workspace_rules_models import (
    CODEX_MAX_POLICY_BYTES,
    WORKSPACE_RULE_MACHINE_LOCAL_RE,
    AgyAlwaysOn,
    AgyGlob,
    AgyManual,
    AgyModelDecision,
    ClaudeAlways,
    ClaudePaths,
    RenderedWorkspaceRuleFile,
    WorkspaceRule,
    WorkspaceRuleBundle,
)
from artagon_agent_gen.domain.templates._workspace_rules_policy import (
    WorkspaceRulePolicy,
    validate_workspace_rule_bundle,
)
from artagon_agent_gen.domain.templates.codex_execpolicy import render_codex_execpolicy
from artagon_agent_gen.domain.templates.rules import ANTIGRAVITY_MAX_RULE_BYTES
from artagon_agent_gen.shims.paths import check_no_control_or_surrogate


def _normalize_body_markdown(raw_body: str, rel_body_path: str) -> str:
    try:
        check_no_control_or_surrogate(raw_body, allow_lf_tab=True)
    except ValueError as exc:
        raise DomainError(
            f"Rule body {rel_body_path} contains forbidden control characters or CR/CRLF",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
            details={"body_path": rel_body_path},
        ) from exc
    stripped = raw_body.lstrip("\n").rstrip("\n")
    if not stripped.strip():
        raise DomainError(
            f"Rule body {rel_body_path} must not be empty",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
            details={"body_path": rel_body_path},
        )
    return stripped + "\n"


def _compile_project_token_regex(tokens: tuple[str, ...]) -> re.Pattern[str] | None:
    if not tokens:
        return None
    parts: list[str] = []
    for token in sorted(set(tokens)):
        if token.endswith("*"):
            parts.append(re.escape(token[:-1]) + r"[A-Za-z0-9_]*")
        else:
            parts.append(re.escape(token))
    return re.compile(r"(?:^|[^A-Za-z0-9_])(" + "|".join(parts) + r")(?:[^A-Za-z0-9_]|$)")


def render_claude_workspace_rule(rule: WorkspaceRule, normalized_body: str) -> str:
    """Deterministically render a `.claude/rules/<slug>.md` document."""
    activation = rule.claude
    if activation is None:
        raise DomainError(
            f"Rule {rule.slug} does not declare a Claude activation",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
            details={"slug": rule.slug},
        )
    match activation:
        case ClaudeAlways():
            return normalized_body
        case ClaudePaths():
            path_lines = [
                f"  - {json.dumps(item, ensure_ascii=False)}" for item in activation.paths
            ]
            return "---\npaths:\n" + "\n".join(path_lines) + "\n---\n\n" + normalized_body
    assert_never(activation)


def render_antigravity_workspace_rule(rule: WorkspaceRule, normalized_body: str) -> str:
    """Deterministically render a `.agents/rules/<slug>.md` document."""
    activation = rule.antigravity
    if activation is None:
        raise DomainError(
            f"Rule {rule.slug} does not declare an Antigravity activation",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
            details={"slug": rule.slug},
        )
    desc_literal = json.dumps(rule.description, ensure_ascii=False)
    match activation:
        case AgyAlwaysOn():
            return f"---\ntrigger: always_on\ndescription: {desc_literal}\n---\n\n{normalized_body}"
        case AgyGlob():
            joined = json.dumps(", ".join(activation.globs), ensure_ascii=False)
            return (
                f"---\ntrigger: glob\nglobs: {joined}\ndescription: {desc_literal}\n---\n\n"
                + normalized_body
            )
        case AgyModelDecision():
            return (
                f"---\ntrigger: model_decision\ndescription: {desc_literal}\n---\n\n"
                + normalized_body
            )
        case AgyManual():
            return f"---\ntrigger: manual\ndescription: {desc_literal}\n---\n\n{normalized_body}"
    assert_never(activation)


def _check_rendered_payload(
    *,
    rel_path: str,
    content: str,
    max_bytes: int,
    generic_token_re: re.Pattern[str] | None,
    target_dir: Literal[".claude/rules", ".agents/rules", ".codex/rules"],
) -> RenderedWorkspaceRuleFile:
    if WORKSPACE_RULE_MACHINE_LOCAL_RE.search(content) is not None:
        raise DomainError(
            f"Rendered rule {rel_path} contains a forbidden machine-local path or file URI",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.HOME_PATH_LEAK,
            details={"rel_path": rel_path},
        )
    if generic_token_re is not None and (hit := generic_token_re.search(content)) is not None:
        raise DomainError(
            f"Generic rule {rel_path} leaks project token '{hit.group(1)}'",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
            details={"rel_path": rel_path, "token": hit.group(1)},
        )
    raw = content.encode("utf-8")
    if len(raw) > max_bytes:
        raise DomainError(
            f"Rendered rule {rel_path} exceeds {max_bytes} UTF-8 byte limit ({len(raw)} bytes)",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
            details={"rel_path": rel_path, "byte_length": len(raw), "max_bytes": max_bytes},
        )
    digest = hashlib.sha256(raw).hexdigest()
    return RenderedWorkspaceRuleFile(
        rel_path=RawSafeRelPath(rel_path),
        content=content,
        sha256=RawSha256Hex(digest),
        byte_length=len(raw),
        target_dir=target_dir,
    )


def _compile_markdown_rule(
    rule: WorkspaceRule,
    bodies: Mapping[str, str],
    *,
    max_rule_bytes: int,
    token_re: re.Pattern[str] | None,
) -> list[RenderedWorkspaceRuleFile]:
    body_key = str(rule.body.path)
    raw_body = bodies.get(body_key)
    if raw_body is None:
        raise DomainError(
            f"Rule {rule.slug} references missing body file {body_key}",
            exit_code=ExitCode.IO_CONFIG,
            reason_code=ReasonCode.IO_CONFIG_ERROR,
            details={"slug": rule.slug, "body_path": body_key},
        )
    normalized = _normalize_body_markdown(raw_body, body_key)
    generic_re = token_re if rule.scope == "generic" else None
    rendered: list[RenderedWorkspaceRuleFile] = []
    if rule.claude is not None:
        rendered.append(
            _check_rendered_payload(
                rel_path=f".claude/rules/{rule.slug}.md",
                content=render_claude_workspace_rule(rule, normalized),
                max_bytes=max_rule_bytes,
                generic_token_re=generic_re,
                target_dir=".claude/rules",
            )
        )
    if rule.antigravity is not None:
        rendered.append(
            _check_rendered_payload(
                rel_path=f".agents/rules/{rule.slug}.md",
                content=render_antigravity_workspace_rule(rule, normalized),
                max_bytes=max_rule_bytes,
                generic_token_re=generic_re,
                target_dir=".agents/rules",
            )
        )
    return rendered


def compile_workspace_rule_bundle_in_memory(
    bundle: WorkspaceRuleBundle,
    bodies: Mapping[str, str],
    *,
    policy: WorkspaceRulePolicy | None = None,
) -> tuple[RenderedWorkspaceRuleFile, ...]:
    """Validate and render 100% of workspace rule artifacts in memory before any disk I/O."""
    validate_workspace_rule_bundle(bundle, policy)
    max_rule_bytes = ANTIGRAVITY_MAX_RULE_BYTES if policy is None else policy.max_rule_bytes
    max_codex_bytes = CODEX_MAX_POLICY_BYTES if policy is None else policy.max_codex_policy_bytes
    policy_tokens: set[str] = set(policy.required_project_tokens) if policy is not None else set()
    effective_tokens = tuple(sorted(set(bundle.project_tokens) | policy_tokens))
    token_re = _compile_project_token_regex(effective_tokens)
    outputs: list[RenderedWorkspaceRuleFile] = []
    for rule in bundle.rules:
        outputs.extend(
            _compile_markdown_rule(
                rule,
                bodies,
                max_rule_bytes=max_rule_bytes,
                token_re=token_re,
            )
        )
    for codex_bundle in bundle.exec_policies:
        outputs.append(
            _check_rendered_payload(
                rel_path=f".codex/rules/{codex_bundle.slug}.rules",
                content=render_codex_execpolicy(codex_bundle),
                max_bytes=max_codex_bytes,
                generic_token_re=None,
                target_dir=".codex/rules",
            )
        )
    outputs.sort(key=lambda item: str(item.rel_path))
    return tuple(outputs)


__all__ = [
    "compile_workspace_rule_bundle_in_memory",
    "render_antigravity_workspace_rule",
    "render_claude_workspace_rule",
    "validate_workspace_rule_bundle",
]
