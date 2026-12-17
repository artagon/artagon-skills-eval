"""Offline artifact-to-provider-schema classifier and validator for `lint --provider-schemas`."""

from __future__ import annotations

import tomllib
from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import Final, cast

from artagon_agent_gen.domain.errors import DomainError
from artagon_agent_gen.domain.lint.models import (
    LintFinding,
    LintSeverity,
    LintTargetFamily,
)
from artagon_agent_gen.shell.lint.provider_schemas import (
    ProviderSchemaCatalog,
    validate_instance_with_provider_schema,
)
from artagon_agent_gen.shell.loaders.mcp import strict_json_loads, strict_yaml_loads
from artagon_agent_gen.shims.parsing import FrontmatterSplitError, split_frontmatter

_EXACT_JSON_SCHEMAS: Final[tuple[tuple[str, str], ...]] = (
    (".claude-plugin/plugin.json", "claude/plugin-manifest.official-ref.schema.json"),
    (".codex-plugin/plugin.json", "codex/plugin-manifest.derived.schema.json"),
    (".copilot-plugin/plugin.json", "copilot/plugin-manifest.derived.schema.json"),
    (".plugin/plugin.json", "copilot/plugin-manifest.derived.schema.json"),
    ("claude/hooks.json", "claude/hooks.derived.schema.json"),
    ("codex/hooks.json", "codex/hooks.derived.schema.json"),
    ("com.github.copilot/hooks.json", "copilot/hooks.derived.schema.json"),
    (".mcp.json", "claude/mcp-config.derived.schema.json"),
)
_MD_DIR_SCHEMAS: Final[tuple[tuple[str, str], ...]] = (
    ("/claude/agents/", "claude/agent-frontmatter.derived.schema.json"),
    ("/claude/commands/", "claude/command-frontmatter.derived.schema.json"),
    ("/com.github.copilot/commands/", "copilot/command-frontmatter.derived.schema.json"),
    ("/cao-profiles/", "cao/agent_profile.schema.json"),
    ("/kimi/agents/", "kimi/agent-frontmatter.derived.schema.json"),
    ("/antigravity/agents/", "antigravity/agent-config.source-derived.schema.json"),
)
_SKILL_DIR_SCHEMAS: Final[tuple[tuple[str, str], ...]] = (
    ("/claude/skills/", "claude/skill-frontmatter.derived.schema.json"),
    ("/codex/skills/", "codex/skill-frontmatter.derived.schema.json"),
    ("/com.github.copilot/skills/", "copilot/skill-frontmatter.derived.schema.json"),
    ("/kimi/skills/", "kimi/skill-frontmatter.derived.schema.json"),
)


def _json_schema_for_path(normalized: str) -> str | None:
    for suffix, schema in _EXACT_JSON_SCHEMAS:
        if normalized == suffix or normalized.endswith(f"/{suffix}"):
            return schema
    return None


def _skill_schema_for_path(prefixed: str) -> str:
    for marker, schema in _SKILL_DIR_SCHEMAS:
        if marker in prefixed:
            return schema
    return "antigravity/agent-skill-frontmatter.spec-derived.schema.json"


def _markdown_schema_for_path(normalized: str) -> str | None:
    prefixed = f"/{normalized}"
    if PurePosixPath(normalized).name == "SKILL.md":
        return _skill_schema_for_path(prefixed)
    if normalized.endswith(".agent.md") and "/agents/" in prefixed:
        return "copilot/agent-frontmatter.derived.schema.json"
    if not normalized.endswith(".md"):
        return None
    for marker, schema in _MD_DIR_SCHEMAS:
        if marker in prefixed:
            return schema
    return None


def _schema_error_finding(
    rel_path: str,
    schema_rel: str,
    detail: str,
    family: LintTargetFamily,
) -> LintFinding:
    return LintFinding(
        rule_id="AG-SCHEMA-001",
        code="provider_schema_invalid",
        severity=LintSeverity.ERROR,
        path=rel_path,
        message=f"Schema '{schema_rel}': {detail}",
        family=family,
    )


def _validate_pairs(
    catalog: ProviderSchemaCatalog,
    rel_path: str,
    pairs: list[tuple[str, object]],
    family: LintTargetFamily,
) -> tuple[LintFinding, ...]:
    out: list[LintFinding] = []
    for schema_rel, instance in pairs:
        for err in validate_instance_with_provider_schema(catalog, schema_rel, instance):
            out.append(_schema_error_finding(rel_path, schema_rel, err, family))
    return tuple(out)


def _validate_json_artifact(
    catalog: ProviderSchemaCatalog,
    rel_path: str,
    schema_rel: str,
    clean_text: str,
    family: LintTargetFamily,
) -> tuple[LintFinding, ...]:
    try:
        parsed = strict_json_loads(clean_text)
    except DomainError as exc:
        return (_schema_error_finding(rel_path, schema_rel, str(exc), family),)
    return _validate_pairs(catalog, rel_path, [(schema_rel, parsed)], family)


def _validate_openai_yaml(
    catalog: ProviderSchemaCatalog,
    rel_path: str,
    clean_text: str,
    family: LintTargetFamily,
) -> tuple[LintFinding, ...]:
    schema_rel = "codex/openai-skill-metadata.derived.schema.json"
    try:
        parsed = strict_yaml_loads(clean_text)
    except DomainError as exc:
        return (_schema_error_finding(rel_path, schema_rel, str(exc), family),)
    return _validate_pairs(catalog, rel_path, [(schema_rel, parsed)], family)


def _validate_codex_toml(
    catalog: ProviderSchemaCatalog,
    rel_path: str,
    clean_text: str,
    family: LintTargetFamily,
) -> tuple[LintFinding, ...]:
    schema_rel = "codex/custom-agent-toml.derived.schema.json"
    try:
        parsed = tomllib.loads(clean_text)
    except tomllib.TOMLDecodeError as exc:
        return (_schema_error_finding(rel_path, schema_rel, str(exc), family),)
    pairs: list[tuple[str, object]] = [(schema_rel, parsed)]
    if "mcp_servers" in parsed:
        pairs.append(
            ("codex/mcp-config-toml.derived.schema.json", {"mcp_servers": parsed["mcp_servers"]})
        )
    return _validate_pairs(catalog, rel_path, pairs, family)


def _validate_markdown_frontmatter(
    catalog: ProviderSchemaCatalog,
    rel_path: str,
    schema_rel: str,
    clean_text: str,
    family: LintTargetFamily,
) -> tuple[LintFinding, ...]:
    try:
        fm_text, _ = split_frontmatter(clean_text)
        parsed = strict_yaml_loads(fm_text)
    except (FrontmatterSplitError, DomainError):
        return ()
    if not isinstance(parsed, Mapping):
        return ()
    return _validate_pairs(
        catalog, rel_path, [(schema_rel, dict(cast("Mapping[str, object]", parsed)))], family
    )


def validate_file_against_provider_schemas(
    catalog: ProviderSchemaCatalog,
    rel_path: str,
    text: str,
    *,
    family: LintTargetFamily,
) -> tuple[LintFinding, ...]:
    """Validate one known provider artifact against its matching packaged Draft 2020-12 schema."""
    normalized = rel_path.removeprefix("./").lstrip("/")
    clean_text = text.replace("\r\n", "\n").replace("\r", "\n")
    json_schema = _json_schema_for_path(normalized)
    if json_schema is not None:
        return _validate_json_artifact(catalog, rel_path, json_schema, clean_text, family)
    if normalized == "agents/openai.yaml" or normalized.endswith("/agents/openai.yaml"):
        return _validate_openai_yaml(catalog, rel_path, clean_text, family)
    if "/codex/agents/" in f"/{normalized}" and normalized.endswith(".toml"):
        return _validate_codex_toml(catalog, rel_path, clean_text, family)
    md_schema = _markdown_schema_for_path(normalized)
    if md_schema is not None:
        return _validate_markdown_frontmatter(catalog, rel_path, md_schema, clean_text, family)
    return ()


__all__ = ["validate_file_against_provider_schemas"]
