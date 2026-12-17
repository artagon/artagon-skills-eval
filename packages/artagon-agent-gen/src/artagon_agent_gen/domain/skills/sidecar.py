"""OpenAI Codex skill metadata sidecar ADT (agents/openai.yaml)."""

from __future__ import annotations

from typing import Annotated, Final, Literal

from pydantic import AfterValidator, Field, StrictBool, StrictStr

from artagon_agent_gen.domain.base import FrozenBase
from artagon_agent_gen.domain.primitives import (
    LoopbackOrHttpsUrl,
    SingleLineDescription,
)
from artagon_agent_gen.shims.paths import (
    check_no_control_or_surrogate,
    check_no_machine_local_paths,
    validate_safe_rel_path,
)

HEX_COLOR_SCHEMA_PATTERN: Final[str] = r"^#(?:[0-9A-Fa-f]{3}|[0-9A-Fa-f]{6})$"

type HexColor = Annotated[
    StrictStr,
    Field(min_length=4, max_length=7, pattern=HEX_COLOR_SCHEMA_PATTERN),
]


def _validate_sidecar_icon_path(value: str) -> str:
    """Validate a clean relative icon path, permitting an optional leading './'."""
    check_no_control_or_surrogate(value, allow_lf_tab=False)
    check_no_machine_local_paths(value)
    stripped = value[2:] if value.startswith("./") else value
    _ = validate_safe_rel_path(stripped)
    return value


type SidecarIconPath = Annotated[
    StrictStr,
    Field(min_length=1, max_length=512),
    AfterValidator(_validate_sidecar_icon_path),
]

type OpenAiToolTransport = Literal["streamable_http", "stdio", "sse", "http"]


class OpenAiSkillInterface(FrozenBase):
    """Presentation fields inside agents/openai.yaml `interface`."""

    display_name: SingleLineDescription | None = None
    short_description: SingleLineDescription | None = None
    icon_small: SidecarIconPath | None = None
    icon_large: SidecarIconPath | None = None
    brand_color: HexColor | None = None
    default_prompt: SingleLineDescription | None = None

    def to_wire_dict(self) -> dict[str, object]:
        """Serialize populated interface fields matching openai-skill-metadata schema."""
        pairs: tuple[tuple[str, str | None], ...] = (
            ("display_name", self.display_name),
            ("short_description", self.short_description),
            ("icon_small", self.icon_small),
            ("icon_large", self.icon_large),
            ("brand_color", self.brand_color),
            ("default_prompt", self.default_prompt),
        )
        return {key: val for key, val in pairs if val is not None}


class OpenAiSkillPolicy(FrozenBase):
    """Invocation policy block inside agents/openai.yaml `policy`."""

    allow_implicit_invocation: StrictBool = True

    def to_wire_dict(self) -> dict[str, object]:
        """Serialize policy fields matching openai-skill-metadata schema."""
        return {"allow_implicit_invocation": self.allow_implicit_invocation}


class OpenAiSkillToolDep(FrozenBase):
    """Single tool dependency entry inside agents/openai.yaml `dependencies.tools[]`."""

    type: SingleLineDescription
    value: SingleLineDescription
    description: SingleLineDescription | None = None
    transport: OpenAiToolTransport | None = None
    url: LoopbackOrHttpsUrl | None = None

    def to_wire_dict(self) -> dict[str, object]:
        """Serialize tool dependency entry matching openai-skill-metadata schema."""
        out: dict[str, object] = {"type": self.type, "value": self.value}
        if self.description is not None:
            out["description"] = self.description
        if self.transport is not None:
            out["transport"] = self.transport
        if self.url is not None:
            out["url"] = self.url
        return out


class OpenAiSkillDependencies(FrozenBase):
    """Tool dependency list inside agents/openai.yaml `dependencies`."""

    tools: tuple[OpenAiSkillToolDep, ...] = ()

    def to_wire_dict(self) -> dict[str, object]:
        """Serialize dependencies block matching openai-skill-metadata schema."""
        return {"tools": [tool.to_wire_dict() for tool in self.tools]}


class OpenAiSkillSidecar(FrozenBase):
    """Codex skills/<name>/agents/openai.yaml sidecar matching derived JSON schema."""

    interface: OpenAiSkillInterface | None = None
    policy: OpenAiSkillPolicy | None = None
    dependencies: OpenAiSkillDependencies | None = None

    def to_wire_dict(self) -> dict[str, object]:
        """Serialize sidecar to a closed JSON-safe dict matching the Codex derived schema."""
        out: dict[str, object] = {}
        if self.interface is not None:
            out["interface"] = self.interface.to_wire_dict()
        if self.policy is not None:
            out["policy"] = self.policy.to_wire_dict()
        if self.dependencies is not None:
            out["dependencies"] = self.dependencies.to_wire_dict()
        return out


__all__ = [
    "HEX_COLOR_SCHEMA_PATTERN",
    "HexColor",
    "OpenAiSkillDependencies",
    "OpenAiSkillInterface",
    "OpenAiSkillPolicy",
    "OpenAiSkillSidecar",
    "OpenAiSkillToolDep",
    "OpenAiToolTransport",
    "SidecarIconPath",
]
