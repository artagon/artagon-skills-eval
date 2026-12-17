"""All 8 provider plugin/extension manifest emitters (strict schema parity & opt-in Gemini)."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final, Literal, cast

from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.primitives import SafeRelPath
from artagon_agent_gen.domain.templates.plugins import (
    MANIFEST_DESCRIPTORS,
    MANIFEST_FORMAT_PATHS,
    CodexPluginInterface,
    GeminiExtensionSetting,
    PluginAuthor,
    PluginManifestFormat,
    PluginManifestSpec,
)
from artagon_agent_gen.shell.templates._common import (
    TemplateArtifact,
    dump_json_pretty,
    make_template_artifact,
)
from artagon_agent_gen.shell.templates._manifest_mcp import translate_manifest_mcp_map

MANIFEST_FORMAT_HARNESS: Final[Mapping[PluginManifestFormat, HarnessId]] = MappingProxyType(
    {fmt: descriptor.harness for fmt, descriptor in MANIFEST_DESCRIPTORS.items()}
)


def _dot_slash(path: SafeRelPath) -> str:
    return f"./{path}"


def _path_or_paths(paths: tuple[SafeRelPath, ...]) -> str | list[str] | None:
    if not paths:
        return None
    if len(paths) == 1:
        return _dot_slash(paths[0])
    return [_dot_slash(p) for p in paths]


def _author_dict(author: PluginAuthor) -> dict[str, str]:
    out: dict[str, str] = {"name": author.name}
    if author.email is not None:
        out["email"] = author.email
    if author.url is not None:
        out["url"] = author.url
    return out


def _common_metadata(spec: PluginManifestSpec) -> dict[str, object]:
    doc: dict[str, object] = {
        "name": str(spec.name),
        "version": spec.version,
        "description": spec.description,
    }
    if spec.author is not None:
        doc["author"] = _author_dict(spec.author)
    if spec.homepage is not None:
        doc["homepage"] = spec.homepage
    if spec.repository is not None:
        doc["repository"] = spec.repository
    if spec.license is not None:
        doc["license"] = spec.license
    if spec.keywords:
        doc["keywords"] = list(spec.keywords)
    return doc


def _codex_interface_dict(iface: CodexPluginInterface) -> dict[str, object]:
    pairs: tuple[tuple[str, object], ...] = (
        ("displayName", iface.display_name),
        ("shortDescription", iface.short_description),
        ("longDescription", iface.long_description),
        ("developerName", iface.developer_name),
        ("category", iface.category),
        ("capabilities", list(iface.capabilities) if iface.capabilities else None),
        ("websiteURL", iface.website_url),
        ("privacyPolicyURL", iface.privacy_policy_url),
        ("termsOfServiceURL", iface.terms_of_service_url),
        ("defaultPrompt", list(iface.default_prompt) if iface.default_prompt else None),
        ("brandColor", iface.brand_color),
        ("composerIcon", iface.composer_icon),
        ("logo", iface.logo),
        ("screenshots", list(iface.screenshots) if iface.screenshots else None),
    )
    return {key: val for key, val in pairs if val is not None}


def _gemini_setting_dict(setting: GeminiExtensionSetting) -> dict[str, object]:
    return {
        "name": setting.name,
        "description": setting.description,
        "envVar": str(setting.env_var),
        "sensitive": setting.sensitive,
    }


def _effective_hooks(
    spec: PluginManifestSpec,
    harness: HarnessId,
    derived_hooks: Mapping[HarnessId, SafeRelPath] | None,
) -> str | None:
    if derived_hooks is not None and harness in derived_hooks:
        return _dot_slash(derived_hooks[harness])
    return _dot_slash(spec.hooks_path) if spec.hooks_path is not None else None


def _attach_path_components(
    doc: dict[str, object],
    spec: PluginManifestSpec,
    *,
    harness: HarnessId,
    include_agents: bool,
    include_commands: bool,
    include_rules: bool,
) -> None:
    skills_val = _path_or_paths(spec.skills_paths)
    if skills_val is not None:
        doc["skills"] = skills_val
    if include_agents and spec.agents_paths:
        doc["agents"] = (
            [_dot_slash(p) for p in spec.agents_paths]
            if harness is HarnessId.CLAUDE
            else _path_or_paths(spec.agents_paths)
        )
    if include_commands and spec.commands_paths:
        doc["commands"] = _path_or_paths(spec.commands_paths)
    if include_rules and spec.rules_paths:
        doc["rules"] = _path_or_paths(spec.rules_paths)


def _attach_runtime_components(
    doc: dict[str, object],
    spec: PluginManifestSpec,
    *,
    harness: HarnessId,
    derived_hooks: Mapping[HarnessId, SafeRelPath] | None,
    remote_url_key: Literal["url", "serverUrl", "httpUrl"],
    include_stdio_type: bool,
) -> None:
    hooks_val = _effective_hooks(spec, harness, derived_hooks)
    if hooks_val is not None:
        doc["hooks"] = hooks_val
    if spec.mcp_servers:
        translated_mcp = translate_manifest_mcp_map(
            spec.mcp_servers,
            harness=harness,
            remote_url_key=remote_url_key,
            include_stdio_type=include_stdio_type,
        )
        if translated_mcp:
            doc["mcpServers"] = translated_mcp


def _build_gemini_extension_payload(spec: PluginManifestSpec) -> dict[str, object]:
    doc: dict[str, object] = {
        "name": str(spec.name),
        "version": spec.version,
        "description": spec.description,
        "contextFileName": "EXTENSION.md",
    }
    if spec.mcp_servers:
        translated_mcp = translate_manifest_mcp_map(
            spec.mcp_servers,
            harness=HarnessId.GEMINI,
            remote_url_key="httpUrl",
            include_stdio_type=False,
        )
        if translated_mcp:
            doc["mcpServers"] = translated_mcp
    if spec.gemini_settings:
        doc["settings"] = [_gemini_setting_dict(s) for s in spec.gemini_settings]
    return doc


def _base_manifest_payload(
    spec: PluginManifestSpec,
    fmt: PluginManifestFormat,
    *,
    derived_hooks: Mapping[HarnessId, SafeRelPath] | None = None,
) -> dict[str, object]:
    """Build deterministic wire JSON payload for one of the 8 PluginManifestFormat variants."""
    descriptor = MANIFEST_DESCRIPTORS[fmt]
    if descriptor.extension:
        return _build_gemini_extension_payload(spec)
    doc = _common_metadata(spec)
    harness = MANIFEST_FORMAT_HARNESS[fmt]
    _attach_path_components(
        doc,
        spec,
        harness=harness,
        include_agents=descriptor.agents,
        include_commands=descriptor.commands,
        include_rules=descriptor.rules,
    )
    _attach_runtime_components(
        doc,
        spec,
        harness=harness,
        derived_hooks=derived_hooks,
        remote_url_key=descriptor.remote_url_key,
        include_stdio_type=descriptor.stdio_type,
    )
    if descriptor.interface and spec.codex_interface is not None:
        iface_doc = _codex_interface_dict(spec.codex_interface)
        if iface_doc:
            doc["interface"] = iface_doc
    return doc


def build_manifest_payload(
    spec: PluginManifestSpec,
    fmt: PluginManifestFormat,
    *,
    derived_hooks: Mapping[HarnessId, SafeRelPath] | None = None,
) -> dict[str, object]:
    doc = _base_manifest_payload(spec, fmt, derived_hooks=derived_hooks)
    override = spec.format_overrides.get(fmt)
    if override is not None:
        changes = cast("Mapping[str, object]", override.model_dump(mode="json", exclude_unset=True))
        for key, value in changes.items():
            if value is None:
                _ = doc.pop(key, None)
            else:
                doc[key] = value
    return doc


def emit_plugin_manifests(
    spec: PluginManifestSpec,
    *,
    derived_hooks: Mapping[HarnessId, SafeRelPath] | None = None,
) -> tuple[TemplateArtifact, ...]:
    """Emit all enabled manifests for a PluginManifestSpec (Gemini opt-in via resolved_formats)."""
    artifacts: list[TemplateArtifact] = []
    owner = str(spec.name)
    for fmt in spec.resolved_formats():
        rel_path = MANIFEST_FORMAT_PATHS[fmt]
        payload = build_manifest_payload(spec, fmt, derived_hooks=derived_hooks)
        artifacts.append(
            make_template_artifact(
                rel_path=str(rel_path),
                text=dump_json_pretty(payload),
                surface="manifests",
                owner=owner,
                harness=MANIFEST_FORMAT_HARNESS[fmt],
            )
        )
    return tuple(sorted(artifacts, key=lambda item: str(item.rel_path)))


__all__ = [
    "MANIFEST_FORMAT_HARNESS",
    "build_manifest_payload",
    "emit_plugin_manifests",
]
