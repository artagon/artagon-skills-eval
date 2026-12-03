"""Subcommand authorization, launch admission, and digest plus version verification."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from expression import Error, Ok

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import Sha256Hex, static_redacted_literal
from artagon_eval_core.domain.types import PersistentMap
from artagon_eval_core.plugins.contracts import AdapterRuntimeDeps
from artagon_eval_core.ports.effects import SubprocessRequest, SubprocessResult
from artagon_eval_core.runtime.latch import CampaignAbortLatch, LaunchBudget
from artagon_eval_skillspec._common import tamper, unavailable
from artagon_eval_skillspec.pin_manifest import HARD_REFUSED_SUBCOMMANDS, ToolPinManifest

SKILLSPEC_EXECUTABLE: Final = "skillspec"
VERSION_TIMEOUT_SECONDS: Final = 15.0
_VERSION_OUTPUT_LIMIT: Final = 512
_TWO_WORD_PREFIXES: Final[frozenset[str]] = frozenset(("boundary",))


@dataclass(frozen=True, slots=True)
class LaunchContext:
    """Everything one `skillspec` spawn needs: ports, clean env, cwd, latch, and budget."""

    deps: AdapterRuntimeDeps
    env: PersistentMap[str, str]
    cwd: Path
    latch: CampaignAbortLatch
    budget: LaunchBudget


@dataclass(frozen=True, slots=True)
class PinnedBinary:
    """A `skillspec` executable whose digest and version matched the pin manifest."""

    path: Path
    sha256: Sha256Hex
    platform: str
    manifest: ToolPinManifest


def _subcommand_tokens(tokens: tuple[str, ...]) -> tuple[str, ...]:
    width = 2 if tokens[:1] and tokens[0] in _TWO_WORD_PREFIXES else 1
    return tokens[:width]


def subcommand_key(tokens: tuple[str, ...]) -> str:
    """Return the pin-manifest key for an argv tail, such as `doctor` or `boundary assess`."""
    return " ".join(_subcommand_tokens(tokens))


def _is_allowlisted(manifest: ToolPinManifest, tokens: tuple[str, ...]) -> bool:
    """Match token by token, so one argv element such as `boundary assess` never passes."""
    head = _subcommand_tokens(tokens)
    return any(tuple(entry.split(" ")) == head for entry in manifest.allowed_subcommands)


def authorize_command(
    manifest: ToolPinManifest, tokens: tuple[str, ...]
) -> EvalResult[tuple[str, ...]]:
    """Fail closed unless the subcommand is allowlisted. This runs before every spawn."""
    if not tokens or any(not token or "\0" in token for token in tokens):
        return Error(
            tamper(
                "skillspec_argv_invalid",
                static_redacted_literal("SkillSpec argv is empty or holds an invalid token"),
            )
        )
    key = subcommand_key(tokens)
    if key in HARD_REFUSED_SUBCOMMANDS or key in manifest.refused_subcommands:
        return Error(
            tamper(
                "skillspec_subcommand_refused",
                static_redacted_literal("Refused mutating SkillSpec subcommand"),
            )
        )
    if not _is_allowlisted(manifest, tokens):
        return Error(
            tamper(
                "skillspec_subcommand_unknown",
                static_redacted_literal("SkillSpec subcommand is not in the pin allowlist"),
            )
        )
    return Ok(tokens)


def spawn(
    ctx: LaunchContext, argv: tuple[str, ...], timeout_seconds: float
) -> EvalResult[SubprocessResult]:
    """Admit one launch through the abort latch and budget, then run it in the clean env."""
    return (
        ctx.latch.check()
        .bind(lambda _: ctx.budget.consume())
        .bind(
            lambda _: ctx.deps.subprocess.run(
                SubprocessRequest(
                    argv=argv, cwd=ctx.cwd, env=ctx.env, timeout_seconds=timeout_seconds
                )
            )
        )
    )


def _verify_digest(ctx: LaunchContext, path: Path, expected: Sha256Hex) -> EvalResult[Path]:
    def compare(actual: Sha256Hex) -> EvalResult[Path]:
        if actual != expected:
            return Error(
                tamper(
                    "skillspec_binary_sha256_mismatch",
                    static_redacted_literal("SkillSpec binary digest does not match the pin"),
                )
            )
        return Ok(path)

    if not path.is_absolute():
        return Error(
            tamper(
                "skillspec_binary_path_relative",
                static_redacted_literal("SkillSpec binary path must be absolute"),
            )
        )
    return ctx.deps.fs.sha256_regular_file(path).bind(compare)


def _verify_version(ctx: LaunchContext, manifest: ToolPinManifest, path: Path) -> EvalResult[Path]:
    def compare(result: SubprocessResult) -> EvalResult[Path]:
        banner = result.stdout[:_VERSION_OUTPUT_LIMIT]
        matched = re.search(manifest.version_regex, banner) is not None
        if result.returncode != 0 or result.timed_out or not matched:
            return Error(
                tamper(
                    "skillspec_version_mismatch",
                    static_redacted_literal("SkillSpec version output does not match the pin"),
                )
            )
        return Ok(path)

    return spawn(ctx, (str(path), manifest.version_flag), VERSION_TIMEOUT_SECONDS).bind(compare)


def verify_pinned_binary(
    ctx: LaunchContext, manifest: ToolPinManifest, platform: str
) -> EvalResult[PinnedBinary]:
    """Resolve `skillspec`, then verify its SHA-256 and `--version` output against the pin."""
    expected = manifest.artifacts.get(platform)
    if expected is None:
        return Error(
            tamper(
                "skillspec_platform_unpinned",
                static_redacted_literal("Pin manifest has no artifact digest for this platform"),
            )
        )
    located = ctx.deps.subprocess.which(SKILLSPEC_EXECUTABLE, path_env=ctx.env.get("PATH"))
    return (
        located.map_error(
            lambda _: unavailable(
                "skillspec_binary_missing",
                static_redacted_literal("Pinned skillspec binary was not found on PATH"),
            )
        )
        .bind(lambda path: _verify_digest(ctx, path, expected))
        .bind(lambda path: _verify_version(ctx, manifest, path))
        .map(
            lambda path: PinnedBinary(
                path=path, sha256=expected, platform=platform, manifest=manifest
            )
        )
    )


def run_skillspec_command(
    ctx: LaunchContext, binary: PinnedBinary, tokens: tuple[str, ...], timeout_seconds: float
) -> EvalResult[SubprocessResult]:
    """Authorize the subcommand against the pin, then spawn the verified absolute binary."""

    def launch(allowed: tuple[str, ...]) -> EvalResult[SubprocessResult]:
        return spawn(ctx, (str(binary.path), *allowed), timeout_seconds)

    return authorize_command(binary.manifest, tokens).bind(launch)
