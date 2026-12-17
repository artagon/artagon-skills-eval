"""Discriminated MarketplaceSource union, MarketplacePluginEntry, and MarketplaceSpec ADTs."""

from __future__ import annotations

import re
from typing import Annotated, Final, Literal

from pydantic import Field, field_validator, model_validator

from artagon_agent_gen.domain.base import FrozenBase
from artagon_agent_gen.domain.primitives import (
    GitHubIdent,
    KebabSlug,
    LoopbackOrHttpsUrl,
    SafeRelPath,
    SafeText,
    SingleLineDescription,
)
from artagon_agent_gen.domain.templates._types import SemVerStr, strip_optional_dot_slash
from artagon_agent_gen.domain.templates.plugins import PluginAuthor
from artagon_agent_gen.shims.paths import check_no_control_or_surrogate

type MarketplaceInstallationPolicy = Literal[
    "AVAILABLE",
    "INSTALLED_BY_DEFAULT",
    "NOT_AVAILABLE",
]
type MarketplaceAuthPolicy = Literal["ON_INSTALL", "ON_USE", "NONE"]

_SAFE_GIT_REF_RE: Final[re.Pattern[str]] = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._/-]{0,127}\Z")


class LocalRelativeSource(FrozenBase):
    """Local repository-contained plugin source under `./` (zero default on kind tag)."""

    kind: Literal["local"]
    path: SafeRelPath

    @field_validator("path", mode="before")
    @classmethod
    def _normalize_dot_slash(cls, value: object) -> object:
        return strip_optional_dot_slash(value)

    @property
    def dot_slash_path(self) -> str:
        """Return canonical `./`-prefixed local containment wire path."""
        return f"./{self.path}"


class GitHubMarketplaceSource(FrozenBase):
    """GitHub repository plugin source with safe git ref hygiene (zero default on kind tag)."""

    kind: Literal["github"]
    owner: GitHubIdent | KebabSlug
    repo: GitHubIdent | KebabSlug
    git_ref: SafeText | None = None

    @field_validator("git_ref")
    @classmethod
    def _validate_git_ref(cls, value: SafeText | None) -> SafeText | None:
        if value is None:
            return None
        check_no_control_or_surrogate(value, allow_lf_tab=False)
        if _SAFE_GIT_REF_RE.match(value) is None or ".." in value or value.endswith("/"):
            raise ValueError("Invalid git_ref format for GitHub marketplace source")
        if "//" in value or value.endswith(".lock"):
            raise ValueError("Invalid git_ref format for GitHub marketplace source")
        return value


class HttpsMarketplaceSource(FrozenBase):
    """Remote marketplace repository URL."""

    kind: Literal["https_url"]
    url: LoopbackOrHttpsUrl


type MarketplaceSource = Annotated[
    LocalRelativeSource | GitHubMarketplaceSource | HttpsMarketplaceSource,
    Field(discriminator="kind"),
]


class MarketplacePluginEntry(FrozenBase):
    """Single plugin entry in a Claude/Codex/Copilot plugin marketplace catalog."""

    name: KebabSlug
    source: MarketplaceSource
    description: SingleLineDescription | None = None
    version: SemVerStr | None = None
    category: SingleLineDescription | None = None
    installation_policy: MarketplaceInstallationPolicy = "AVAILABLE"
    authentication_policy: MarketplaceAuthPolicy = "ON_USE"


class MarketplaceSpec(FrozenBase):
    """Canonical plugin marketplace catalog specification (Claude & Codex compatible)."""

    name: KebabSlug
    owner: PluginAuthor
    description: SingleLineDescription | None = None
    display_name: SingleLineDescription | None = Field(default=None, alias="displayName")
    plugin_root: SafeRelPath | None = None
    plugins: tuple[MarketplacePluginEntry, ...]

    @field_validator("plugin_root", mode="before")
    @classmethod
    def _normalize_plugin_root(cls, value: object) -> object:
        return strip_optional_dot_slash(value)

    @model_validator(mode="after")
    def _reject_duplicate_plugins(self) -> MarketplaceSpec:
        names = [str(entry.name) for entry in self.plugins]
        if len(names) != len(set(names)):
            raise ValueError("MarketplaceSpec must not contain duplicate plugin names")
        return self


__all__ = [
    "GitHubMarketplaceSource",
    "HttpsMarketplaceSource",
    "LocalRelativeSource",
    "MarketplaceAuthPolicy",
    "MarketplaceInstallationPolicy",
    "MarketplacePluginEntry",
    "MarketplaceSource",
    "MarketplaceSpec",
]
