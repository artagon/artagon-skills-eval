"""Canonical 8-manifest PluginManifestSpec, PluginAuthor, Gemini settings, and Codex interface."""

from __future__ import annotations

from typing import Annotated, cast

from pydantic import (
    AfterValidator,
    Field,
    SerializerFunctionWrapHandler,
    StrictBool,
    field_validator,
    model_serializer,
    model_validator,
)

from artagon_agent_gen.domain.base import FrozenBase
from artagon_agent_gen.domain.collections import (
    PersistentMap,
    SortedUniqueStrTuple,
    pmap_empty,
)
from artagon_agent_gen.domain.mcp.servers import McpServerSpec, StdioMcpServer
from artagon_agent_gen.domain.primitives import (
    EnvVarName,
    KebabSlug,
    LoopbackOrHttpsUrl,
    McpServerKey,
    NonEmptyPrompt,
    SafeRelPath,
    SingleLineDescription,
)
from artagon_agent_gen.domain.security.secrets import LiteralSecretValue
from artagon_agent_gen.domain.templates._formats import (
    DEFAULT_PLUGIN_MANIFEST_FORMATS,
    MANIFEST_DESCRIPTORS,
    MANIFEST_FORMAT_PATHS,
    ManifestFormatDescriptor,
    PluginManifestFormat,
)
from artagon_agent_gen.domain.templates._types import (
    DotSlashRelPath,
    SemVerStr,
    validate_single_line_tokens,
)


class PluginAuthor(FrozenBase):
    """Canonical plugin or marketplace author descriptor."""

    name: SingleLineDescription
    email: SingleLineDescription | None = None
    url: LoopbackOrHttpsUrl | None = None


class GeminiExtensionSetting(FrozenBase):
    """Enterprise Gemini extension setting entry (`gemini-extension.json` `settings[]`)."""

    name: SingleLineDescription
    description: SingleLineDescription
    env_var: EnvVarName = Field(alias="envVar")
    sensitive: StrictBool = False


class CodexPluginInterface(FrozenBase):
    """Strict `.codex-plugin/plugin.json` `interface` block matching Codex derived schema."""

    display_name: SingleLineDescription | None = Field(default=None, alias="displayName")
    short_description: SingleLineDescription | None = Field(
        default=None,
        alias="shortDescription",
    )
    long_description: NonEmptyPrompt | None = Field(default=None, alias="longDescription")
    developer_name: SingleLineDescription | None = Field(default=None, alias="developerName")
    category: SingleLineDescription | None = None
    capabilities: tuple[SingleLineDescription, ...] = ()
    website_url: LoopbackOrHttpsUrl | None = Field(default=None, alias="websiteURL")
    privacy_policy_url: LoopbackOrHttpsUrl | None = Field(default=None, alias="privacyPolicyURL")
    terms_of_service_url: LoopbackOrHttpsUrl | None = Field(
        default=None,
        alias="termsOfServiceURL",
    )
    default_prompt: tuple[SingleLineDescription, ...] = Field(default=(), alias="defaultPrompt")
    brand_color: SingleLineDescription | None = Field(default=None, alias="brandColor")
    composer_icon: DotSlashRelPath | None = Field(default=None, alias="composerIcon")
    logo: DotSlashRelPath | None = None
    screenshots: tuple[DotSlashRelPath, ...] = ()

    @field_validator("capabilities", "default_prompt")
    @classmethod
    def _reject_duplicate_interface_tokens(
        cls,
        value: tuple[SingleLineDescription, ...],
    ) -> tuple[SingleLineDescription, ...]:
        if len(set(value)) != len(value):
            raise ValueError("Codex interface list fields must not contain duplicate entries")
        return value

    @field_validator("screenshots")
    @classmethod
    def _reject_duplicate_screenshots(
        cls,
        value: tuple[DotSlashRelPath, ...],
    ) -> tuple[DotSlashRelPath, ...]:
        if len(set(value)) != len(value):
            raise ValueError("Codex interface screenshots must not contain duplicate paths")
        return value


def _empty_mcp_servers() -> PersistentMap[McpServerKey, McpServerSpec]:
    return pmap_empty()


def _server_has_literal_secret(server: McpServerSpec) -> bool:
    if isinstance(server, StdioMcpServer):
        return any(isinstance(val, LiteralSecretValue) for val in server.env.values())
    return any(isinstance(val, LiteralSecretValue) for val in server.headers.values())


def _component_ref(path: str) -> str:
    from artagon_agent_gen.shims.paths import validate_safe_rel_path

    if not path.startswith("./"):
        raise ValueError("Component path must start with ./")
    _ = validate_safe_rel_path(path[2:].removesuffix("/"))
    return path


type ComponentRef = Annotated[str, AfterValidator(_component_ref)]


class ManifestOverride(FrozenBase):
    """Typed provider metadata and component paths. Explicit null omits a field."""

    description: SingleLineDescription | None = None
    author: PluginAuthor | None = None
    license: SingleLineDescription | None = None
    homepage: LoopbackOrHttpsUrl | None = None
    repository: LoopbackOrHttpsUrl | None = None
    skills: ComponentRef | tuple[ComponentRef, ...] | None = None
    agents: ComponentRef | tuple[ComponentRef, ...] | None = None

    @model_serializer(mode="wrap")
    def _serialize_patch(self, handler: SerializerFunctionWrapHandler) -> dict[str, object]:
        data = cast("dict[str, object]", handler(self))
        return {key: val for key, val in data.items() if key in self.model_fields_set}


def _empty_overrides() -> PersistentMap[PluginManifestFormat, ManifestOverride]:
    return pmap_empty()


class PluginManifestSpec(FrozenBase):
    """Single source of truth for projecting up to 8 provider plugin/extension manifests."""

    name: KebabSlug
    version: SemVerStr
    description: SingleLineDescription
    author: PluginAuthor | None = None
    license: SingleLineDescription | None = None
    homepage: LoopbackOrHttpsUrl | None = None
    repository: LoopbackOrHttpsUrl | None = None
    keywords: SortedUniqueStrTuple = ()
    formats: tuple[PluginManifestFormat, ...] = DEFAULT_PLUGIN_MANIFEST_FORMATS
    agents_paths: tuple[SafeRelPath, ...] = ()
    skills_paths: tuple[SafeRelPath, ...] = ()
    commands_paths: tuple[SafeRelPath, ...] = ()
    rules_paths: tuple[SafeRelPath, ...] = ()
    hooks_path: SafeRelPath | None = None
    mcp_servers: PersistentMap[McpServerKey, McpServerSpec] = Field(
        default_factory=_empty_mcp_servers
    )
    gemini_settings: tuple[GeminiExtensionSetting, ...] = ()
    codex_interface: CodexPluginInterface | None = None
    format_overrides: PersistentMap[PluginManifestFormat, ManifestOverride] = Field(
        default_factory=_empty_overrides
    )
    extra_formats: tuple[PluginManifestFormat, ...] = ()
    emit_gemini_extension: StrictBool = False

    @field_validator("keywords")
    @classmethod
    def _validate_keywords(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return validate_single_line_tokens(value, reject_duplicates=False)

    @field_validator("formats", "extra_formats")
    @classmethod
    def _reject_duplicate_formats(
        cls,
        value: tuple[PluginManifestFormat, ...],
    ) -> tuple[PluginManifestFormat, ...]:
        if len(set(value)) != len(value):
            raise ValueError("PluginManifestSpec.formats must not contain duplicate entries")
        return value

    @field_validator("agents_paths", "skills_paths", "commands_paths", "rules_paths")
    @classmethod
    def _reject_duplicate_component_paths(
        cls,
        value: tuple[SafeRelPath, ...],
    ) -> tuple[SafeRelPath, ...]:
        if len(set(value)) != len(value):
            raise ValueError("PluginManifestSpec component paths must not contain duplicates")
        return value

    @field_validator("gemini_settings")
    @classmethod
    def _reject_duplicate_gemini_env_vars(
        cls,
        value: tuple[GeminiExtensionSetting, ...],
    ) -> tuple[GeminiExtensionSetting, ...]:
        env_vars = [str(item.env_var) for item in value]
        if len(env_vars) != len(set(env_vars)):
            raise ValueError("Gemini extension settings must not repeat env_var names")
        return value

    @field_validator("format_overrides")
    @classmethod
    def _validate_overrides(
        cls, overrides: PersistentMap[PluginManifestFormat, ManifestOverride]
    ) -> PersistentMap[PluginManifestFormat, ManifestOverride]:
        for fmt, override in overrides.items():
            if "description" in override.model_fields_set and override.description is None:
                raise ValueError("A provider override must retain the manifest description")
            if override.agents is not None and not MANIFEST_DESCRIPTORS[fmt].agents:
                raise ValueError("Manifest format does not support agents")
            if fmt is PluginManifestFormat.CLAUDE and isinstance(override.agents, str):
                raise ValueError("Claude manifest agents must be an array of file paths")
            if MANIFEST_DESCRIPTORS[fmt].extension and override.model_fields_set - {"description"}:
                raise ValueError("Gemini metadata override supports description only")
        return overrides

    @model_validator(mode="after")
    def _validate_manifest_invariants(self) -> PluginManifestSpec:
        if (
            PluginManifestFormat.GEMINI_EXTENSION in self.formats
            and not self.emit_gemini_extension
            and PluginManifestFormat.GEMINI_EXTENSION not in self.extra_formats
        ):
            raise ValueError(
                "PluginManifestFormat.GEMINI_EXTENSION requires emit_gemini_extension=True"
            )
        if any(_server_has_literal_secret(srv) for srv in self.mcp_servers.values()):
            raise ValueError("PluginManifestSpec forbids LiteralSecretValue in mcp_servers")
        return self

    def resolved_formats(self) -> tuple[PluginManifestFormat, ...]:
        """Return effective manifest formats including opt-in GEMINI_EXTENSION when enabled."""
        alias = (PluginManifestFormat.GEMINI_EXTENSION,) if self.emit_gemini_extension else ()
        return tuple(dict.fromkeys((*self.formats, *self.extra_formats, *alias)))


__all__ = [
    "DEFAULT_PLUGIN_MANIFEST_FORMATS",
    "MANIFEST_DESCRIPTORS",
    "MANIFEST_FORMAT_PATHS",
    "CodexPluginInterface",
    "GeminiExtensionSetting",
    "ManifestFormatDescriptor",
    "ManifestOverride",
    "PluginAuthor",
    "PluginManifestFormat",
    "PluginManifestSpec",
]
