"""Confined loader for the optional non-trust layered config overlay (user, then project)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Final, cast

from artagon_agent_gen.domain.config.overlay import (
    ConfigOverlay,
    merge_config_overlays,
    parse_config_overlay,
)
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.primitives import RawSafeRelPath, SafeRelPath
from artagon_agent_gen.shell.bootstrap import AppContext, open_confined_root

USER_OVERLAY_REL_PATH: Final[SafeRelPath] = RawSafeRelPath(".config/artagon/agent-gen-overlay.json")
PROJECT_OVERLAY_REL_PATH: Final[SafeRelPath] = RawSafeRelPath(".agent-gen/overlay.json")


def load_overlay_layer(root_dir: Path, rel_path: SafeRelPath, ctx: AppContext) -> ConfigOverlay:
    """Load one optional overlay file beneath a confined root; a missing file is empty."""
    if not root_dir.is_dir():
        return ConfigOverlay()
    with open_confined_root(ctx, root_dir, writable=False) as root:
        snap = ctx.fs.read_regular_snapshot(root, rel_path)
    if not snap.exists or snap.content is None:
        return ConfigOverlay()
    try:
        raw = cast("object", json.loads(snap.content.decode("utf-8")))
    except ValueError as exc:
        raise DomainError(
            "Config overlay is not valid UTF-8 JSON",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.SCHEMA_PARSE_ERROR,
        ) from exc
    return parse_config_overlay(raw)


def load_config_overlay(ctx: AppContext, *, project_dir: Path | None = None) -> ConfigOverlay:
    """Merge the user overlay with the optional project overlay (project fields win)."""
    layers = [load_overlay_layer(ctx.env.home_dir(), USER_OVERLAY_REL_PATH, ctx)]
    if project_dir is not None:
        layers.append(load_overlay_layer(project_dir, PROJECT_OVERLAY_REL_PATH, ctx))
    return merge_config_overlays(*layers)


__all__ = [
    "PROJECT_OVERLAY_REL_PATH",
    "USER_OVERLAY_REL_PATH",
    "load_config_overlay",
    "load_overlay_layer",
]
