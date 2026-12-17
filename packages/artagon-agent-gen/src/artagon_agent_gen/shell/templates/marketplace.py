"""Claude `.claude-plugin/marketplace.json` and Codex `.agents/plugins/marketplace.json` emitters."""

from __future__ import annotations

from typing import Final, assert_never

from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.primitives import RawSafeRelPath, SafeRelPath
from artagon_agent_gen.domain.templates.marketplace import (
    GitHubMarketplaceSource,
    HttpsMarketplaceSource,
    LocalRelativeSource,
    MarketplacePluginEntry,
    MarketplaceSpec,
)
from artagon_agent_gen.domain.templates.plugins import PluginAuthor
from artagon_agent_gen.shell.templates._common import (
    TemplateArtifact,
    dump_json_pretty,
    make_template_artifact,
)

CLAUDE_MARKETPLACE_REL_PATH: Final[SafeRelPath] = RawSafeRelPath(".claude-plugin/marketplace.json")
CODEX_MARKETPLACE_REL_PATH: Final[SafeRelPath] = RawSafeRelPath(".agents/plugins/marketplace.json")


def _author_to_dict(author: PluginAuthor) -> dict[str, str]:
    out: dict[str, str] = {"name": author.name}
    if author.email is not None:
        out["email"] = author.email
    if author.url is not None:
        out["url"] = author.url
    return out


def _claude_source_value(entry: MarketplacePluginEntry) -> object:
    src = entry.source
    match src:
        case LocalRelativeSource():
            return src.dot_slash_path
        case HttpsMarketplaceSource():
            return {"source": "url", "url": src.url}
        case GitHubMarketplaceSource():
            obj: dict[str, str] = {"source": "github", "repo": f"{src.owner}/{src.repo}"}
            if src.git_ref is not None:
                obj["ref"] = src.git_ref
            return obj
    assert_never(src)


def _claude_plugin_entry(entry: MarketplacePluginEntry) -> dict[str, object]:
    row: dict[str, object] = {
        "name": str(entry.name),
        "source": _claude_source_value(entry),
    }
    if entry.description is not None:
        row["description"] = entry.description
    if entry.version is not None:
        row["version"] = entry.version
    if entry.category is not None:
        row["category"] = entry.category
    return row


def build_claude_marketplace_payload(spec: MarketplaceSpec) -> dict[str, object]:
    """Build deterministic `.claude-plugin/marketplace.json` wire payload."""
    doc: dict[str, object] = {"name": str(spec.name)}
    if spec.description is not None:
        doc["description"] = spec.description
    doc["owner"] = _author_to_dict(spec.owner)
    if spec.plugin_root is not None:
        doc["metadata"] = {"pluginRoot": f"./{spec.plugin_root}"}
    doc["plugins"] = [_claude_plugin_entry(entry) for entry in spec.plugins]
    return doc


def _codex_source_value(entry: MarketplacePluginEntry) -> dict[str, str]:
    src = entry.source
    match src:
        case LocalRelativeSource():
            return {"source": "local", "path": src.dot_slash_path}
        case HttpsMarketplaceSource():
            return {"source": "url", "url": src.url}
        case GitHubMarketplaceSource():
            obj: dict[str, str] = {
                "source": "github",
                "owner": str(src.owner),
                "repo": str(src.repo),
            }
            if src.git_ref is not None:
                obj["ref"] = src.git_ref
            return obj
    assert_never(src)


def _codex_plugin_entry(entry: MarketplacePluginEntry) -> dict[str, object]:
    row: dict[str, object] = {
        "name": str(entry.name),
        "source": _codex_source_value(entry),
        "policy": {
            "installation": entry.installation_policy,
            "authentication": entry.authentication_policy,
        },
    }
    if entry.category is not None:
        row["category"] = entry.category
    if entry.description is not None:
        row["description"] = entry.description
    if entry.version is not None:
        row["version"] = entry.version
    return row


def build_codex_marketplace_payload(spec: MarketplaceSpec) -> dict[str, object]:
    """Build deterministic `.agents/plugins/marketplace.json` wire payload."""
    display = spec.display_name if spec.display_name is not None else str(spec.name)
    return {
        "name": str(spec.name),
        "interface": {"displayName": display},
        "plugins": [_codex_plugin_entry(entry) for entry in spec.plugins],
    }


def emit_marketplace_files(spec: MarketplaceSpec) -> tuple[TemplateArtifact, ...]:
    """Emit both Claude `.claude-plugin/marketplace.json` and Codex `.agents/plugins/marketplace.json`."""
    owner = str(spec.name)
    claude_art = make_template_artifact(
        rel_path=str(CLAUDE_MARKETPLACE_REL_PATH),
        text=dump_json_pretty(build_claude_marketplace_payload(spec)),
        surface="marketplace",
        owner=owner,
        harness=HarnessId.CLAUDE,
    )
    codex_art = make_template_artifact(
        rel_path=str(CODEX_MARKETPLACE_REL_PATH),
        text=dump_json_pretty(build_codex_marketplace_payload(spec)),
        surface="marketplace",
        owner=owner,
        harness=HarnessId.CODEX,
    )
    return (codex_art, claude_art)


__all__ = [
    "CLAUDE_MARKETPLACE_REL_PATH",
    "CODEX_MARKETPLACE_REL_PATH",
    "build_claude_marketplace_payload",
    "build_codex_marketplace_payload",
    "emit_marketplace_files",
]
