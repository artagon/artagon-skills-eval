"""Provider descriptors for staged plugin manifest projection."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Final, Literal

from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.primitives import RawSafeRelPath, SafeRelPath


class PluginManifestFormat(StrEnum):
    """All 8 supported provider plugin and extension manifest output formats."""

    ANTIGRAVITY_ROOT = "antigravity_root"
    CLAUDE = "claude"
    COPILOT_PRIMARY = "copilot_primary"
    COPILOT_LEGACY = "copilot_legacy"
    CODEX = "codex"
    KIMI_ROOT = "kimi_root"
    KIMI_HIDDEN = "kimi_hidden"
    GEMINI_EXTENSION = "gemini_extension"


@dataclass(frozen=True, slots=True)
class ManifestFormatDescriptor:
    path: SafeRelPath
    harness: HarnessId
    agents: bool = False
    commands: bool = False
    rules: bool = False
    interface: bool = False
    extension: bool = False
    remote_url_key: Literal["url", "serverUrl", "httpUrl"] = "url"
    stdio_type: bool = False


MANIFEST_DESCRIPTORS: Final[Mapping[PluginManifestFormat, ManifestFormatDescriptor]] = (
    MappingProxyType(
        {
            PluginManifestFormat.ANTIGRAVITY_ROOT: ManifestFormatDescriptor(
                RawSafeRelPath("plugin.json"),
                HarnessId.ANTIGRAVITY,
                agents=True,
                rules=True,
                remote_url_key="serverUrl",
            ),
            PluginManifestFormat.CLAUDE: ManifestFormatDescriptor(
                RawSafeRelPath(".claude-plugin/plugin.json"),
                HarnessId.CLAUDE,
                agents=True,
                commands=True,
                stdio_type=True,
            ),
            PluginManifestFormat.COPILOT_PRIMARY: ManifestFormatDescriptor(
                RawSafeRelPath(".plugin/plugin.json"),
                HarnessId.COPILOT,
                agents=True,
                commands=True,
                stdio_type=True,
            ),
            PluginManifestFormat.COPILOT_LEGACY: ManifestFormatDescriptor(
                RawSafeRelPath(".copilot-plugin/plugin.json"),
                HarnessId.COPILOT,
                agents=True,
                commands=True,
                stdio_type=True,
            ),
            PluginManifestFormat.CODEX: ManifestFormatDescriptor(
                RawSafeRelPath(".codex-plugin/plugin.json"), HarnessId.CODEX, interface=True
            ),
            PluginManifestFormat.KIMI_ROOT: ManifestFormatDescriptor(
                RawSafeRelPath("kimi.plugin.json"), HarnessId.KIMI
            ),
            PluginManifestFormat.KIMI_HIDDEN: ManifestFormatDescriptor(
                RawSafeRelPath(".kimi-plugin/plugin.json"), HarnessId.KIMI
            ),
            PluginManifestFormat.GEMINI_EXTENSION: ManifestFormatDescriptor(
                RawSafeRelPath("gemini-extension.json"),
                HarnessId.GEMINI,
                extension=True,
                remote_url_key="httpUrl",
            ),
        }
    )
)
MANIFEST_FORMAT_PATHS: Final[Mapping[PluginManifestFormat, SafeRelPath]] = MappingProxyType(
    {k: v.path for k, v in MANIFEST_DESCRIPTORS.items()}
)
DEFAULT_PLUGIN_MANIFEST_FORMATS: Final[tuple[PluginManifestFormat, ...]] = tuple(
    k for k, v in MANIFEST_DESCRIPTORS.items() if not v.extension
)
